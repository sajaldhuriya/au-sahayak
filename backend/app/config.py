import os
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlsplit

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolves to project root assuming backend/app/config.py
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


SECRET_KEYS = (
    "ADMIN_SECRET_KEY", "QDRANT_API_KEY", "POSTGRES_PASSWORD", "POSTGRES_APP_PASSWORD",
    "DEEPSEEK_API_KEY", "GROQ_API_KEY", "LOGFIRE_TOKEN","LANGFUSE_SECRET_KEY","AU_FLOW_TOKEN",
)


def browser_environment():
    """Crawler and browser subprocesses need system paths, never server credentials."""
    allowed = {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE",
        "LOCALAPPDATA", "APPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
        "DISPLAY", "XDG_RUNTIME_DIR", "LANG", "PYTHONDONTWRITEBYTECODE",
    }
    return {k: v for k, v in os.environ.items() if k.upper() in allowed}


def _check_file():
    """Run only in the isolated preflight process, without inherited credentials."""
    import sys
    from dotenv import dotenv_values

    via_stdin = sys.argv[2:] == ["--secrets-stdin"]
    if len(sys.argv) != 2 and not via_stdin:
        raise SystemExit("Usage: python -m app.config PATH_TO_DEPLOYMENT_ENV")
    values = dotenv_values(sys.argv[1], interpolate=False, encoding="utf-8-sig")
    if via_stdin:
        import json
        overrides = json.load(sys.stdin)
        if not isinstance(overrides, dict) or any(
            k not in SECRET_KEYS or values.get(k) or not isinstance(v, str)
            for k, v in overrides.items()
        ):
            raise SystemExit("Unexpected secret overrides")
        values.update(overrides)
    path = Path(sys.argv[1]).resolve()
    mode = values.get("AU_ENV")
    if mode not in {"staging", "production"} or path.name != f".env.{mode}":
        raise SystemExit("Use .env.staging or .env.production with a matching AU_ENV")
    if any(k.startswith(("VITE_", "COMPOSE_", "DOCKER_")) for k in values):
        raise SystemExit("Unexpected frontend or deployment override in server settings")
    credentials = [(values.get(k) or "").strip() for k in SECRET_KEYS if values.get(k)]
    if len(credentials) != len(set(credentials)) or any(
        not v or "$" in v or "\n" in v or v.lower() in {"changeme", "replace_me", "placeholder"}
        for v in credentials
    ):
        raise SystemExit("Use distinct, non-placeholder, single-line literal credentials without dollar signs")
    for name in (".env", ".env.staging", ".env.production", "backend/.env"):
        other = path.parent / name
        if other == path or not other.is_file():
            continue
        peer = dotenv_values(other, interpolate=False, encoding="utf-8-sig")
        if any((peer.get(k) or "").strip() in credentials for k in SECRET_KEYS):
            raise SystemExit(f"Credential reuse detected with {name}")
        if name in {".env.staging", ".env.production"} and any(
            values.get(k) and values[k] in (peer.get("API_DOMAIN"), peer.get("FRONTEND_DOMAIN"))
            for k in ("API_DOMAIN", "FRONTEND_DOMAIN")
        ):
            raise SystemExit("Staging and production need separate domains")
    if (values.get("POSTGRES_HOST") != "postgres" or values.get("POSTGRES_PORT") != "5432"
            or not all((values.get(k) or "").strip() for k in ("POSTGRES_DB", "POSTGRES_USER"))
            or len((values.get("POSTGRES_PASSWORD") or "").strip()) < 32):
        raise SystemExit("Check POSTGRES_HOST, POSTGRES_PORT, POSTGRES_DB, POSTGRES_USER and POSTGRES_PASSWORD")
    if values.get("POSTGRES_USER") == "au_runtime" or values.get("POSTGRES_APP_PASSWORD") == values.get("POSTGRES_PASSWORD"):
        raise SystemExit("Use separate PostgreSQL administrator and runtime credentials")
    os.environ.clear()
    os.environ.update({k: v for k, v in values.items() if v is not None})


if __name__ == "__main__":
    _check_file()

USE_LOCAL_ENV = os.getenv("AU_ENV", "local") == "local"


if os.getenv("AU_CONTAINER") == "1" and os.getenv("AU_ENV") not in {"production", "staging"}:
    raise SystemExit("Containers require staging or production mode")


def _https_origin(value: str) -> bool:
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        return (url.scheme == "https" and "." in host and not host.endswith(".invalid")
                and url.netloc == host and value == f"https://{host}"
                and host.isascii() and len(host) <= 253 and not host.split(".")[-1].isdigit()
                and all(1 <= len(part) <= 63 and part[0] != "-" and part[-1] != "-"
                        and part.replace("-", "").isalnum() for part in host.split(".")))
    except ValueError:
        return False


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(_PROJECT_ROOT / ".env", ".env") if USE_LOCAL_ENV else None,
        hide_input_in_errors=True,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    AU_ENV: Literal["local", "staging", "production"] = "local"
    OPERATIONAL_DB: Literal["sqlite", "postgres"] = "sqlite"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "au_sahayak"
    POSTGRES_APP_PASSWORD: SecretStr = SecretStr("")

    PROJECT_ROOT: Path = _PROJECT_ROOT
    AU_QUERY_DEBUG: bool = False
    LANGFUSE_BASE_URL: str = ""
    LANGFUSE_PUBLIC_KEY: str = Field(default="",repr=False,exclude=True)
    LANGFUSE_SECRET_KEY: str = Field(default="",repr=False,exclude=True)
    AU_FLOW_TOKEN: str = Field(default="",repr=False,exclude=True)
    AU_TRACE_EXCERPTS: bool = False
    AU_LOCAL_EXCERPTS: bool = False
    AU_SINGLE_PASS: bool = False
    AU_WEB_INTERACTIVE: bool = False
    ADMIN_SECRET_KEY: str = Field(default="", repr=False, exclude=True)
    AU_SCRAPER_PYTHON: Optional[str] = None

    # Data & SQLite paths
    # The V3 snapshot retains the v2_cpu directory layout inside its own root.
    RAW_JSON_PATH: Path = _PROJECT_ROOT / "data/indexes/v2_cpu/raw/au_bank_rag_clean.json"
    FALLBACK_JSON_PATH: Path = RAW_JSON_PATH
    SQLITE_DIR: Path = _PROJECT_ROOT / "data" / "sqlite"
    STATE_DB_PATH: Path = _PROJECT_ROOT / "data/indexes/v2_cpu/ingestion_state.db"
    PARENT_DB_PATH: Path = _PROJECT_ROOT / "data/indexes/v2_cpu/parent_chunks.db"
    SUPPORT_DB_PATH: Path = SQLITE_DIR / "support_ops.db"
    SESSION_DB_PATH: Path = SQLITE_DIR / "chat_sessions.db"
    CACHE_DB_PATH: Path = _PROJECT_ROOT / "data/indexes/v2_cpu/semantic_cache.db"
    TELEMETRY_DB_PATH: Path = SQLITE_DIR / "telemetry.db"

    # Same-origin widget entry points. Production origins must use HTTPS.
    FRONTEND_DOMAIN: str = ""
    CHAT_ALLOWED_ORIGINS: list[str] = [
        "http://127.0.0.1:8003", "http://localhost:8003",
        "http://127.0.0.1:5175", "http://localhost:5175",
    ]

    # Qdrant configuration
    QDRANT_URL: str = "http://127.0.0.1:6339"
    QDRANT_API_KEY: Optional[str] = Field(default=None, repr=False, exclude=True)
    QDRANT_COLLECTION: str = "au_bank_rag_v3"

    # Local Hybrid Embedding models (FastEmbed)
    DENSE_MODEL_NAME: str = "BAAI/bge-base-en-v1.5"
    SPARSE_MODEL_NAME: str = "Qdrant/bm25"

    # Chunking parameters
    CHILD_CHUNK_SIZE: int = 1000
    AU_SECTION_CHUNKING: bool = False
    CHILD_CHUNK_OVERLAP: int = 150
    UPSERT_BATCH_SIZE: int = 64

    # Hybrid Retrieval & Reranking
    RRF_PREFETCH_LIMIT: int = 20
    WEB_FALLBACK_ENABLED: bool = False
    DUAL_SEARCH: bool = False
    RRF_TOP_K: int = 12
    PAGE_BOOST_MULTIPLIER: float = 1.35
    ENABLE_RERANKER: bool = True
    RERANKER_MODEL_NAME: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    FINAL_PARENT_TOP_N: int = 6

    # Live deployment budgets. Zero disables a provider.
    DEEPSEEK_DAILY_CENTS: int = Field(default=25, ge=0, le=100000000)
    DEEPSEEK_RPM: int = Field(default=30, ge=0, le=100000000)
    DEEPSEEK_DAILY_REQUESTS: int = Field(default=500, ge=0, le=100000000)
    GROQ_RPM: int = Field(default=10, ge=0, le=100000000)
    GROQ_DAILY_REQUESTS: int = Field(default=100, ge=0, le=100000000)
    GROQ_TPM: int = Field(default=8000, ge=0, le=100000000)
    GROQ_DAILY_TOKENS: int = Field(default=200000, ge=0, le=100000000)

    # LLM & Diagnostic Escalation Gate
    ANSWER_CACHE_ENABLED: bool = True
    GROQ_FAILOVER_ENABLED: bool = True
    GROQ_API_KEY: Optional[str] = Field(default=None, repr=False, exclude=True)
    LLM_MODEL_NAME: str = "openai/gpt-oss-120b"
    # Blank disables failover. Both clients use the same Groq credentials.
    LLM_FALLBACK_MODEL_NAME: str = "openai/gpt-oss-20b"
    WEB_SEARCH_MODEL_NAME: str = "openai/gpt-oss-20b"
    RETRIEVAL_CONFIDENCE_THRESHOLD: float = 0.25
    MIN_DIAGNOSTIC_TURNS: int = 2


PROJECT_ROOT = _PROJECT_ROOT


def validate_production(cfg: Settings) -> None:
    """Validate the V3 container contract before any services start."""
    if cfg.AU_ENV == "local":
        return
    errors = []
    if os.getenv("AU_TRACE_MODE", "off") not in {"off", "production"}:
        errors.append("AU_TRACE_MODE")
    if cfg.QDRANT_COLLECTION not in {"au_bank_rag_v2", "au_bank_rag_v3"} or cfg.WEB_FALLBACK_ENABLED:
        errors.append("Unsupported server retrieval profile")
    if cfg.AU_LOCAL_EXCERPTS or cfg.AU_TRACE_EXCERPTS or cfg.AU_FLOW_TOKEN or cfg.AU_SINGLE_PASS:
        errors.append("Local diagnostic options must be disabled")
    if os.getenv("AU_TRACE_EXPORT")=="langfuse" and not (
            _https_origin(cfg.LANGFUSE_BASE_URL) and cfg.LANGFUSE_PUBLIC_KEY and cfg.LANGFUSE_SECRET_KEY):
        errors.append("Langfuse HTTPS origin and credentials")
    if os.getenv("AU_TRACE_EXPORT", "off") not in {"off", "logfire","langfuse"}:
        errors.append("AU_TRACE_EXPORT")
    if cfg.OPERATIONAL_DB != "postgres":
        errors.append("OPERATIONAL_DB")
    if cfg.POSTGRES_HOST != "postgres" or cfg.POSTGRES_PORT != 5432 or not cfg.POSTGRES_DB:
        errors.append("PostgreSQL endpoint")
    if len(cfg.POSTGRES_APP_PASSWORD.get_secret_value().strip()) < 32:
        errors.append("POSTGRES_APP_PASSWORD")
    for key, minimum in (("ADMIN_SECRET_KEY", 32), ("QDRANT_API_KEY", 32),
                         ("DEEPSEEK_API_KEY", 1), ("GROQ_API_KEY", 1)):
        if len(os.getenv(key, "").strip()) < minimum:
            errors.append(key)
    origin = "https://" + cfg.FRONTEND_DOMAIN
    if not _https_origin(origin) or cfg.CHAT_ALLOWED_ORIGINS != [origin]:
        errors.append("FRONTEND_DOMAIN")
        errors.append("CHAT_ALLOWED_ORIGINS")
    if not _https_origin("https://" + os.getenv("API_DOMAIN", "")):
        errors.append("API_DOMAIN")
    if cfg.FRONTEND_DOMAIN == os.getenv("API_DOMAIN"):
        errors.append("Use distinct API and frontend domains")
    # Compose provides the proxy address. A file-only preflight may omit it.
    if os.getenv("FORWARDED_ALLOW_IPS", "192.168.245.2" if __name__ == "__main__" else "") != "192.168.245.2":
        errors.append("FORWARDED_ALLOW_IPS")
    if os.getenv("LIVE_CHAT_PROVIDER") != "deepseek":
        errors.append("LIVE_CHAT_PROVIDER")
    if os.getenv("AU_TRACE_EXPORT") == "logfire" and not os.getenv("LOGFIRE_TOKEN", "").strip():
        errors.append("LOGFIRE_TOKEN")
    for key, expected in {
        "AU_QUERY_DEBUG": False, "AU_WEB_INTERACTIVE": False,
        "GROQ_FAILOVER_ENABLED": True, "ANSWER_CACHE_ENABLED": True,
        "QDRANT_URL": "http://qdrant:6333",
        "LLM_MODEL_NAME": "openai/gpt-oss-120b",
        "DENSE_MODEL_NAME": "BAAI/bge-base-en-v1.5", "SPARSE_MODEL_NAME": "Qdrant/bm25",
    }.items():
        if getattr(cfg, key) != expected:
            errors.append(key)
    v2 = "/app/data/indexes/v2_cpu/"
    db = "/app/data/sqlite"
    for key, path in {
        "RAW_JSON_PATH": v2 + "raw/au_bank_rag_clean.json",
        "FALLBACK_JSON_PATH": v2 + "raw/au_bank_rag_clean.json",
        "PARENT_DB_PATH": v2 + "parent_chunks.db", "STATE_DB_PATH": v2 + "ingestion_state.db",
        "CACHE_DB_PATH": v2 + "semantic_cache.db", "SQLITE_DIR": db,
        "SUPPORT_DB_PATH": db + "/support_ops.db", "SESSION_DB_PATH": db + "/chat_sessions.db",
        "TELEMETRY_DB_PATH": db + "/telemetry.db",
    }.items():
        if getattr(cfg, key).as_posix() != path:
            errors.append(key)
    if errors:
        raise ValueError("Invalid production settings: " + ", ".join(errors))


settings = Settings()
validate_production(settings)

if __name__ == "__main__":
    print(f"{settings.AU_ENV.title()} configuration passed offline checks.")
