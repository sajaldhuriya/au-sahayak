"""DeepSeek chat adapter with shared connections for structured model calls."""
import json
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass, field, replace
from functools import lru_cache
from importlib.util import find_spec
from time import perf_counter
from typing import Literal

import httpx
from langchain_core.messages import AIMessage
from pydantic import BaseModel, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.config import PROJECT_ROOT, USE_LOCAL_ENV
from app import provider_budget
from app.llm_resilience import ModelUnavailable
from app.observability import event, usage


@lru_cache(maxsize=32)
def _schema_prompt(schema: type[BaseModel]) -> str:
    """Cache static schema instructions only. Preserve all fields and constraints."""
    definition = schema.model_json_schema()

    def trim_titles(node):
        if not isinstance(node, dict):
            return
        node.pop("title", None)
        for key in ("properties", "$defs"):
            for child in node.get(key, {}).values():
                trim_titles(child)
        trim_titles(node.get("items"))
        for key in ("anyOf", "oneOf", "allOf"):
            for child in node.get(key, []):
                trim_titles(child)

    trim_titles(definition)
    return json.dumps(definition, ensure_ascii=False, separators=(",", ":"))


def _ms(seconds):
    return round(seconds * 1000, 3)


class _Pool:
    """One HTTP client per live API worker, shared by all schema bindings."""

    def __init__(self):
        start = perf_counter()
        self.client = httpx.Client(
            trust_env=False,
            # Negotiate multiplexing when available. Share the same pool across
            # schema bindings and retain idle sockets through normal reading pauses.
            http2=find_spec("h2") is not None,
            timeout=httpx.Timeout(25, connect=6),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10,
                                keepalive_expiry=900),
        )
        self.init_ms = _ms(perf_counter() - start)

    @contextmanager
    def open_stream(self, **options):
        # A stalled first address can block every cold connection. Use a short
        # per-address budget, then allow slow networks the original connect timeout.
        # Never replay a submitted prompt after a read, write or protocol failure.
        from app.observability import checkpoint
        with ExitStack() as stack:
            from app.config import settings
            for attempt, seconds in enumerate((6.0,) if settings.AU_SINGLE_PASS else (1.5, 6.0)):
                checkpoint()
                payload = options["json"]
                inputs = len(json.dumps(payload["messages"], ensure_ascii=False).encode()) + 128
                stack.enter_context(provider_budget.admission("deepseek", inputs, payload["max_tokens"]))
                try:
                    response = stack.enter_context(self.client.stream(
                        "POST", "https://api.deepseek.com/chat/completions",
                        timeout=httpx.Timeout(25, connect=seconds), **options))
                    break
                except httpx.ConnectTimeout:
                    provider_budget.record_usage(0, 0, 0)
                    if attempt or settings.AU_SINGLE_PASS:
                        raise
                    event("deepseek.connect", "timeout", retry_count=1)
            yield response


class _Timing:
    """Request-local HTTPX trace. Never retain transport metadata or content."""

    def __init__(self, pool):
        self.start = perf_counter()
        self.starts = {}
        self.sent = self.first = None
        self.fields = {"client_init_ms": pool.init_ms}

    def trace(self, name, info):
        now = perf_counter()
        if name.endswith(".send_request_body.complete"):
            self.sent = now
        phase, _, state = name.rpartition(".")
        key = {"connect_tcp": "connect_ms", "start_tls": "tls_ms"}.get(phase.rsplit(".", 1)[-1])
        if key and state == "started":
            self.starts[key] = now
        elif key in self.starts and state in ("complete", "failed"):
            self.fields[key] = _ms(now - self.starts[key])

    def headers(self, status):
        self.fields.update(status_code=status, headers_ms=_ms(perf_counter() - self.start))
        if self.sent is not None:
            self.fields["connection_reused"] = "connect_ms" not in self.starts

    def content(self):
        if self.first is None:
            self.first = perf_counter()
            self.fields["ttft_ms"] = _ms(self.first - self.start)
            if self.sent is not None:
                self.fields["after_send_ms"] = _ms(self.first - self.sent)


class LiveSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env" if USE_LOCAL_ENV else None,
                                      hide_input_in_errors=True, extra="ignore")
    LIVE_CHAT_PROVIDER: Literal["groq", "deepseek"] = "deepseek"
    DEEPSEEK_API_KEY: SecretStr = SecretStr("")

    def client(self):
        if self.LIVE_CHAT_PROVIDER == "groq":
            return None
        if not self.DEEPSEEK_API_KEY.get_secret_value().strip():
            raise RuntimeError("DeepSeek live chat requires DEEPSEEK_API_KEY")
        return DeepSeekLive(self.DEEPSEEK_API_KEY, allow_fallback=True)


@dataclass(frozen=True)
class DeepSeekLive:
    key: SecretStr
    schema: type[BaseModel] | None = None
    pool: _Pool = field(default_factory=_Pool, repr=False, compare=False)
    allow_fallback: bool = False  # Standalone evaluation calls stay provider-specific.
    model = "deepseek-flash"
    provider = "deepseek"

    def with_structured_output(self, schema):
        return replace(self, schema=schema)

    def close(self):
        self.pool.client.close()

    def invoke(self, messages):
        turns = [{"role": "user" if role == "human" else role, "content": content}
                 for role, content in messages]
        payload = {"model": self.model, "messages": turns, "temperature": 0.1,
                   "max_tokens": 2400 if self.schema and self.schema.__name__ == "LiveDraft" else 1500, "thinking": {"type": "disabled"}}
        if self.schema:
            turns[0]["content"] += "\nReturn only one JSON object matching this JSON Schema:\n" + _schema_prompt(self.schema)
            payload["response_format"] = {"type": "json_object"}
        # Stream internally for time-to-first-content. The graph only receives
        # the complete result and still performs all existing grounding checks.
        payload.update(stream=True, stream_options={"include_usage": True})
        timing = _Timing(self.pool)
        outcome = "failed"
        try:
            with self.pool.open_stream(
                headers={"Authorization": "Bearer " + self.key.get_secret_value().strip()},
                json=payload, extensions={"trace": timing.trace},
            ) as response:
                timing.headers(response.status_code)
                event("deepseek.connection", "reused" if "connect_ms" not in timing.fields else "new",
                      kind=response.http_version)
                response.raise_for_status()
                text = self._read_stream(response, timing)
            parse_start = perf_counter()
            try:
                result = self.schema.model_validate_json(text) if self.schema else AIMessage(content=text)
            finally:
                timing.fields["parse_ms"] = _ms(perf_counter() - parse_start)
            outcome = "complete"
            return result
        finally:
            event("deepseek.timing", outcome, request_ms=_ms(perf_counter() - timing.start),
                  **timing.fields)

    def _read_stream(self, response, timing):
        from app.observability import checkpoint
        next_check = 0.0
        parts = []
        finish = tokens = None
        done = False
        try:
            for line in response.iter_lines():
                if perf_counter() >= next_check:
                    checkpoint()
                    next_check = perf_counter() + 0.25
                if not line.startswith("data:"):
                    continue  # Blank lines and provider keep-alives are not tokens.
                data = line[5:].strip()
                if data == "[DONE]":
                    done = True
                    continue  # Drain the HTTP body so the pool can reuse this socket.
                if done or not data:
                    continue
                chunk = json.loads(data)
                if "error" in chunk:
                    raise ModelUnavailable("DeepSeek stream error")
                tokens = chunk.get("usage") or tokens
                if not chunk.get("choices"):
                    continue
                choice = chunk["choices"][0]
                content = (choice.get("delta") or {}).get("content")
                if content:
                    if not isinstance(content, str):
                        raise ModelUnavailable("invalid DeepSeek content")
                    timing.content()
                    parts.append(content)
                finish = choice.get("finish_reason") or finish
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            raise ModelUnavailable("invalid DeepSeek stream") from None
        finally:
            if timing.first is not None:
                timing.fields["stream_ms"] = _ms(perf_counter() - timing.first)
            usage(self.model, tokens)
        text = "".join(parts)
        if not done or finish != "stop" or not text.strip():
            timing.fields["finish_reason"] = finish if finish in {"length", "stop", "content_filter"} else "unknown"
            raise ModelUnavailable("incomplete DeepSeek response")
        return text
