"""Private speech worker. Never loads chat settings or provider keys."""
from typing import Literal
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from . import stt, tts, access
from fastapi.middleware.cors import CORSMiddleware

@asynccontextmanager
async def lifespan(app):
    tts.load()
    yield
    stt.pool.shutdown(cancel_futures=True)

app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.include_router(stt.router)


@app.middleware("http")
async def local(request: Request, call_next):
    probe = request.url.path == "/voice/health" and request.method == "GET" and not request.headers.get("origin")
    if not probe and not access.allowed(request.headers):
        return Response(status_code=403)
    if request.method == "POST":
        route = "synthesize" if request.url.path == "/voice/synthesize" else "transcribe"
        if not access.admitted(request.headers, route):
            return Response(status_code=429)
        try:
            size = int(request.headers.get("content-length", "-1"))
        except ValueError:
            return Response(status_code=400)
        if not 0 < size <= (16384 if request.url.path.endswith("/synthesize") else stt.limit):
            return Response(status_code=413)
    result = await call_next(request)
    result.headers["Cache-Control"] = "no-store"
    return result


if access.site:
    app.add_middleware(CORSMiddleware, allow_origins=[access.site],
                       allow_methods=["GET", "POST"], allow_headers=["Content-Type"])


@app.get("/voice/health")
def health():
    return dict(stt=stt.model is not None, live=stt.live, voices=list(tts.voices), speakers=tts.loaded,
                stt_model="kalam-base-int8", load_ms=stt.load_ms)


class Speech(BaseModel):
    language: Literal["auto", "en", "hi", "hinglish"] = "auto"
    text: str = Field(min_length=1, max_length=650)


@app.post("/voice/synthesize")
def speak(body: Speech):
    try:
        return Response(tts.render(body.text, body.language), media_type="audio/wav")
    except ValueError:
        raise HTTPException(422, "No speakable text")
    except Exception:
        raise HTTPException(503, "Speech unavailable")
