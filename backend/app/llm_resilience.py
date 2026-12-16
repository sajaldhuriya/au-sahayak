"""Bounded model failover. Never replay a graph, tool, or ticket operation."""
import math
import threading
import time
from email.utils import parsedate_to_datetime

import httpx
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
    """One process-local cooldown per model, shared with the browser client."""

    def __init__(self):
        self._lock = threading.Lock()
        self._until: dict[str, float] = {}

    def ready(self, model: str) -> bool:
        with self._lock:
            return time.monotonic() >= max(self._until.get(model, 0), self._until.get("*", 0))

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
        # An invalid credential affects the entire client. A permission error
        # can be specific to a single model or browser tool.
        key = "*" if status == 401 else model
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
            except (APIError, httpx.HTTPError, TimeoutError) as exc:
                if not self.failure(name, exc):
                    break
        event("provider.route", "unavailable", reason=role)
        raise ModelUnavailable(role)
