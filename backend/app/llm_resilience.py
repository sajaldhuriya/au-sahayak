"""Bounded model failover. Never replay a graph, tool, or ticket operation."""
import logging
import math
import threading
import time
from email.utils import parsedate_to_datetime

import httpx
from pydantic import ValidationError
from langchain_core.exceptions import OutputParserException
from groq import APIConnectionError, APIError

from app.observability import event
from app.provider_budget import BudgetBlocked


logger = logging.getLogger(__name__)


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
        self._trials: set[str] = set()

    def status(self, model: str) -> str:
        with self._lock:
            if model not in self._until:
                return "eligible"
            if time.monotonic() < self._until[model]:
                return "cooldown"
            return "trial" if model in self._trials else "awaiting_trial"

    def _admit(self, model, started):
        with self._lock:
            if model not in self._until:
                return "eligible"
            if started < self._until[model] or model in self._trials:
                return None
            self._trials.add(model)
            return "trial"

    def ready(self, model: str) -> bool:
        with self._lock:
            return model not in self._trials and time.monotonic() >= self._until.get(model, 0)

    def failure(self, model: str, exc: Exception) -> bool:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None) or getattr(exc, "status_code", None)
        account_error = status in (401, 402, 403)
        transient = (status in (408, 429) or (status is not None and 500 <= status < 600)
                     or isinstance(exc, (APIConnectionError, httpx.TransportError, TimeoutError)))
        if not (account_error or transient):
            event("provider.error", "rejected", model=model, status_code=status)
            return False
        wait = retry_delay(response.headers.get("retry-after") if response is not None else None)
        # Isolate authentication and billing failures to this model.
        key = model
        with self._lock:
            if key not in self._until:
                logger.warning("Provider cooldown started for %s (HTTP %s)", model, status)
            self._until[key] = max(self._until.get(key, 0), time.monotonic() + wait)
        event("provider.cooldown", "paused", model=model, status_code=status, retry_after_s=math.ceil(wait))
        return transient

    def invoke(self, role, messages, candidates, call):
        # One attempt per configured model. SDK retries are disabled.
        for index, (name, runnable) in enumerate(candidates):
            if runnable is None:
                continue
            started = time.monotonic()
            admission = self._admit(name, started)
            if not admission:
                event("provider.route", "cooldown", model=name, reason=role)
                continue
            event("provider.route", "fallback" if index else "primary", model=name, reason=role)
            try:
                result = call(role, runnable, messages, model_name=name)
                # Only a successful request after expiry proves recovery. Do
                # not clear a newer cooldown set by a concurrent failure.
                with self._lock:
                    until = self._until.get(name)
                    recovered = until is not None and started >= until
                    if recovered:
                        del self._until[name]
                if recovered:
                    logger.info("Provider recovered for %s", name)
                    event("provider.cooldown", "recovered", model=name, reason=role)
                return result
            except BudgetBlocked:
                # Try only the independently budgeted backup. Never retry this model.
                continue
            except (ModelUnavailable, ValidationError, OutputParserException) as exc:
                event("provider.error", "invalid_response", model=name, error=type(exc).__name__)
            except (APIError, httpx.HTTPError, TimeoutError) as exc:
                self.failure(name, exc)
            finally:
                if admission == "trial":
                    with self._lock:
                        self._trials.discard(name)
                        if started >= self._until.get(name, float("inf")):
                            self._until[name] = time.monotonic() + 30
        event("provider.route", "unavailable", reason=role)
        raise ModelUnavailable(role)
