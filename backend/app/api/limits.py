"""Single-worker admission control. No cookies, raw forwarding headers or user text."""
from collections import Counter, deque
from dataclasses import dataclass
from math import ceil
from secrets import token_hex
from time import monotonic

from starlette.responses import JSONResponse


@dataclass(frozen=True)
class Policy:
    per_ip: int
    total: int
    concurrent: int
    concurrent_ip: int


# Separate budgets so polling cannot consume turns or staff sign-ins.
POLICIES = {
    "login": Policy(5, 60, 4, 2),
    "session": Policy(12, 120, 8, 3),
    "turn": Policy(15, 60, 2, 2),
    "stream": Policy(60, 300, 24, 6),
    "index": Policy(4, 20, 1, 1),
    "staff": Policy(90, 600, 8, 4),
    "widget": Policy(240, 1800, 16, 8),
}


def category(method, path):
    path = path.rstrip("/")
    if method == "POST":
        if path == "/api/admin/session":
            return "login"
        if path in {"/api/admin/refresh", "/api/admin/ingest", "/api/admin/promote-kb"}:
            return "index"
        if path == "/v1/chat/sessions":
            return "session"
        if path == "/api/chat" or (path.startswith("/v1/chat/") and path.endswith("/turns")):
            return "turn"
    if path.startswith("/v1/chat/") and path.endswith("/events"):
        return "stream"
    if path.startswith(("/api/admin/", "/api/telemetry/")):
        return "staff"
    if path.startswith(("/v1/chat/", "/api/chat")):
        return "widget"
    return None


class Window:
    """The global quota also bounds the number of IP entries in memory."""

    def __init__(self, policy):
        self.policy = policy
        self.history = deque()
        self.active = Counter()
        self.counts = Counter()

    def admit(self, ip, now):
        while self.history and self.history[0][0] <= now - 60:
            _, old = self.history.popleft()
            self.counts[old] -= 1
            if not self.counts[old]:
                del self.counts[old]
        if self.counts[ip] >= self.policy.per_ip:
            oldest = next(t for t, peer in self.history if peer == ip)
            return "rate_limited", max(1, ceil(oldest + 60 - now))
        if len(self.history) >= self.policy.total:
            return "rate_limited", max(1, ceil(self.history[0][0] + 60 - now))
        if (self.active[ip] >= self.policy.concurrent_ip
                or self.active.total() >= self.policy.concurrent):
            return "capacity_busy", 2
        self.history.append((now, ip))
        self.counts[ip] += 1
        self.active[ip] += 1
        return None

    def release(self, ip):
        self.active[ip] -= 1
        if not self.active[ip]:
            del self.active[ip]


class RequestLimits:
    def __init__(self, app, clock=monotonic):
        self.app = app
        self.clock = clock
        self.windows = {name: Window(policy) for name, policy in POLICIES.items()}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "OPTIONS":
            return await self.app(scope, receive, send)
        window = self.windows.get(category(scope["method"], scope["path"]))
        if window is None:
            return await self.app(scope, receive, send)

        # Uvicorn resolves trusted proxy addresses. Admission has no await points
        # on the single event loop. Keep the slot through SSE and BackgroundTasks.
        ip = (scope.get("client") or ("unknown",))[0]
        denied = window.admit(ip, self.clock())
        if denied:
            code, seconds = denied
            response = JSONResponse(
                {"type": "about:blank", "title": "Too Many Requests", "status": 429,
                 "code": code, "requestId": token_hex(12),
                 "detail": f"Please try again in {seconds} seconds."},
                status_code=429, media_type="application/problem+json",
                headers={"Retry-After": str(seconds), "Cache-Control": "no-store"},
            )
            return await response(scope, receive, send)
        try:
            return await self.app(scope, receive, send)
        finally:
            window.release(ip)
