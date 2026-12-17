"""Short-lived staff sessions for the single-worker V2 API."""
import hashlib
import hmac
import secrets
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.config import settings

router = APIRouter(prefix="/api/admin", tags=["Staff sessions"])
TTL = 30 * 60
MAX_SESSIONS = 64
_lock = threading.Lock()
_sessions: dict[bytes, tuple[float, str]] = {}


def _origin(request: Request):
    origin = f"{request.url.scheme}://{request.url.netloc}"
    if (origin not in settings.CHAT_ALLOWED_ORIGINS
            or (request.url.scheme != "https" and
                (settings.AU_ENV != "local" or request.url.hostname not in {"localhost", "127.0.0.1", "::1"}))
            or request.headers.getlist("origin") not in ([], [origin])
            or request.headers.getlist("sec-fetch-site") not in ([], ["same-origin"])
            or (request.method != "GET" and not request.headers.get("origin")
                and request.headers.get("sec-fetch-site") != "same-origin")):
        raise HTTPException(403, "Staff access requires the dashboard origin.")


def _cookie(request: Request) -> str:
    return "__Host-au_staff" if request.url.scheme == "https" else "au_staff"


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _prune(now):
    for digest, (expiry, _) in list(_sessions.items()):
        if expiry <= now:
            del _sessions[digest]


def staff(request: Request, response: Response) -> bytes:
    response.headers["Cache-Control"] = "no-store"
    _origin(request)
    digest = _digest(request.cookies.get(_cookie(request), ""))
    with _lock:
        _prune(time.monotonic())
        session = _sessions.get(digest)
    if not session or not settings.ADMIN_SECRET_KEY.strip():
        raise HTTPException(401, "Staff session expired. Sign in again.")
    supplied = request.headers.getlist("x-csrf-token")
    if len(supplied) != 1 or not hmac.compare_digest(supplied[0].encode(), session[1].encode()):
        raise HTTPException(403, "Staff verification failed. Sign in again.")
    return digest


@router.post("/session")
def sign_in(request: Request, response: Response):
    _origin(request)
    key = settings.ADMIN_SECRET_KEY
    if not key.strip():
        raise HTTPException(503, "Staff access is disabled.")
    credentials = request.headers.getlist("authorization")
    if len(credentials) != 1 or not hmac.compare_digest(credentials[0].encode(), ("Bearer " + key).encode()):
        raise HTTPException(401, "Check your staff key.")
    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    with _lock:
        now = time.monotonic()
        _prune(now)
        _sessions.pop(_digest(request.cookies.get(_cookie(request), "")), None)
        if len(_sessions) >= MAX_SESSIONS:
            raise HTTPException(503, "Too many active staff sessions.")
        _sessions[_digest(token)] = (now + TTL, csrf)
    response.set_cookie(_cookie(request), token, max_age=TTL, httponly=True,
                        secure=request.url.scheme == "https", samesite="strict", path="/")
    response.headers["Cache-Control"] = "no-store"
    return {"csrf": csrf, "expiresIn": TTL}


@router.delete("/session")
def sign_out(request: Request, response: Response, digest: bytes = Depends(staff)):
    with _lock:
        _sessions.pop(digest, None)
    response.delete_cookie(_cookie(request), path="/", secure=request.url.scheme == "https",
                           httponly=True, samesite="strict")
    return {"signedOut": True}
