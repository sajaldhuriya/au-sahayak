"""Bounded model failover. Never replay a graph, tool, or ticket operation."""
import math
import threading
import time
from email.utils import parsedate_to_datetime

import httpx
from pydantic import ValidationError
from langchain_core.exceptions import OutputParserException
from groq import APIConnectionError, APIError

from app.observability import event


class ModelUnavailable(Exception):
    """No eligible model completed the request."""


def retry_delay(value: str | None) -> float:
    """Groq returns seconds. Also accept HTTP dates from an upstream proxy."""
    if value:
        try:
            delay = float(value)
        except ValueError:
            try:
                delay = parsedate_to_datetime(value).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError, OSError):
                return 30.0
        if math.isfinite(delay) and delay >= 0:
            return max(1.0, delay)
    return 30.0


class GroqHealth:
    """Keep provider credentials isolated when a model enters cooldown."""

    def __init__(self):
        self._lock = threading.Lock()
        self._until: dict[str, float] = {}

    def ready(self, model: str) -> bool:
        with self._lock:
            return time.monotonic() >= self._until.get(model, 0)

    def failure(self, model: str, exc: Exception) -> bool:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None) or getattr(exc, "status_code", None)
        auth = status in (401, 403)
        transient = (status in (408, 429) or (status is not None and 500 <= status < 600)
                     or isinstance(exc, (APIConnectionError, httpx.TransportError, TimeoutError)))
        if not (auth or transient):
            event("provider.error", "rejected", model=model, status_code=status)
            return False
        wait = retry_delay(response.headers.get("retry-after") if response is not None else None)
        # An authentication error must not disable a second provider.
        key = model
        with self._lock:
            self._until[key] = max(self._until.get(key, 0), time.monotonic() + wait)
        event("provider.cooldown", "paused", model=model, status_code=status, retry_after_s=math.ceil(wait))
        return transient

    def invoke(self, role, messages, candidates, call):
        # One attempt per configured model. SDK retries are disabled.
        for index, (name, runnable) in enumerate(candidates):
            if runnable is None:
                continue
            if not self.ready(name):
                event("provider.route", "cooldown", model=name, reason=role)
                continue
            event("provider.route", "fallback" if index else "primary", model=name, reason=role)
            try:
                return call(role, runnable, messages, model_name=name)
            except (ModelUnavailable, ValidationError, OutputParserException) as exc:
                event("provider.error", "invalid_response", model=name, error=type(exc).__name__)
            except (APIError, httpx.HTTPError, TimeoutError) as exc:
                self.failure(name, exc)
        event("provider.route", "unavailable", reason=role)
        raise ModelUnavailable(role)
