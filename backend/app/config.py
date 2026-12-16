from pathlib import Path
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolves to project root assuming backend/app/config.py
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(_PROJECT_ROOT / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    PROJECT_ROOT: Path = _PROJECT_ROOT
    AU_QUERY_DEBUG: bool = False
    AU_WEB_INTERACTIVE: bool = False
    ADMIN_SECRET_KEY: str = ""
    AU_SCRAPER_PYTHON: Optional[str] = None

    # Data & SQLite paths
    # Defaults match the V1 collection. V2 supplies its own paths in the root .env.
    RAW_JSON_PATH: Path = _PROJECT_ROOT / "data" / "indexes" / "v1" / "raw" / "au_bank_rag_clean.json"
    FALLBACK_JSON_PATH: Path = _PROJECT_ROOT / "data" / "au_bank_rag_clean.json"
    SQLITE_DIR: Path = _PROJECT_ROOT / "data" / "sqlite"
    STATE_DB_PATH: Path = SQLITE_DIR / "ingestion_state.db"
    PARENT_DB_PATH: Path = SQLITE_DIR / "parent_chunks.db"
    SUPPORT_DB_PATH: Path = SQLITE_DIR / "support_ops.db"
    SESSION_DB_PATH: Path = SQLITE_DIR / "chat_sessions.db"
    CACHE_DB_PATH: Path = SQLITE_DIR / "semantic_cache.db"
    TELEMETRY_DB_PATH: Path = SQLITE_DIR / "telemetry.db"

    # Same-origin widget entry points. Production origins must use HTTPS.
    CHAT_ALLOWED_ORIGINS: list[str] = [
        "http://127.0.0.1:8001", "http://localhost:8001",
        "http://127.0.0.1:5173", "http://localhost:5173",
    ]

    # Qdrant configuration
    QDRANT_URL: str = "http://localhost:6333"
    QDRANT_API_KEY: Optional[str] = None
    QDRANT_COLLECTION: str = "au_bank_rag"

    # Local Hybrid Embedding models (FastEmbed)
    DENSE_MODEL_NAME: str = "BAAI/bge-base-en-v1.5"
    SPARSE_MODEL_NAME: str = "Qdrant/bm25"

    # Chunking parameters
    CHILD_CHUNK_SIZE: int = 1000
    CHILD_CHUNK_OVERLAP: int = 150
    UPSERT_BATCH_SIZE: int = 64

    # Hybrid Retrieval & Reranking
    RRF_PREFETCH_LIMIT: int = 20
    RRF_TOP_K: int = 12
    PAGE_BOOST_MULTIPLIER: float = 1.35
    ENABLE_RERANKER: bool = True
    RERANKER_MODEL_NAME: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    FINAL_PARENT_TOP_N: int = 6

    # LLM & Diagnostic Escalation Gate
    ANSWER_CACHE_ENABLED: bool = True
    GROQ_FAILOVER_ENABLED: bool = True
    GROQ_API_KEY: Optional[str] = None
    LLM_MODEL_NAME: str = "openai/gpt-oss-120b"
    # Blank disables failover. Both clients use the same Groq credentials.
    LLM_FALLBACK_MODEL_NAME: str = "openai/gpt-oss-20b"
    WEB_SEARCH_MODEL_NAME: str = "openai/gpt-oss-20b"
    RETRIEVAL_CONFIDENCE_THRESHOLD: float = 0.25
    MIN_DIAGNOSTIC_TURNS: int = 2


PROJECT_ROOT = _PROJECT_ROOT
settings = Settings()
