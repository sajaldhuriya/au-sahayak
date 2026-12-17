"""Privacy defaults for API logs and deployment-only expiration jobs."""
from contextlib import closing
from datetime import datetime, timezone
import logging
import re
import sqlite3
import threading
import time

from app.config import settings
from app.operations import operational

log = logging.getLogger(__name__)
DAY = 86400


def configure_logs():
    # Uvicorn logs raw paths, query strings, IPs and opaque session identifiers.
    logging.getLogger("uvicorn.access").disabled = True
    for name in ("httpx", "httpcore", "urllib3", "groq", "openai"):
        logging.getLogger(name).setLevel(logging.WARNING)
    for name in ("", "uvicorn", "uvicorn.error"):
        for handler in logging.getLogger(name).handlers:
            if not any(isinstance(f, SafeLog) for f in handler.filters):
                handler.addFilter(SafeLog())


class SafeLog(logging.Filter):
    def filter(self, record):
        from app.guardrails.input_guard import sanitize_pii
        from app.observability import _redact
        try:
            if hasattr(record, "color_message"):
                del record.color_message
            if record.exc_info:
                record.msg = "Operation failed (%s)" % record.exc_info[0].__name__
            else:
                text = _redact(record.getMessage())
                text = re.sub(r"(?i)\b(?:authorization|cookie|set-cookie|x-csrf-token|idempotency-key)\s*[:=].*", "[redacted]", text)
                text = re.sub(r"https?://\S+|\b[st]_[\w-]{20,}|\b[0-9a-fA-F]{64}\b", "[redacted]", text)
                record.msg = sanitize_pii(text)[0].replace("\r", " ").replace("\n", " ")
        except Exception:
            record.msg = "Sensitive diagnostic omitted"
        record.args = ()
        record.exc_info = record.exc_text = record.stack_info = None
        return True


def prune(now, folder):
    """Only app-owned, time-limited records. Ticket history needs separate approval."""
    cutoff = datetime.fromtimestamp(now - 30 * DAY, timezone.utc).isoformat()
    rules = (
        (settings.SESSION_DB_PATH, "sessions", "DELETE FROM widget_sessions WHERE expires_at <= ?", now),
        (settings.CACHE_DB_PATH, "cache", "DELETE FROM semantic_cache WHERE created_at <= ?", now - DAY),
        (settings.TELEMETRY_DB_PATH, "telemetry", "DELETE FROM telemetry_events WHERE created_at < ?", cutoff),
    )
    for path, lock, statement, threshold in rules:
        with operational(path, write=lock) as conn:
            conn.execute(statement, (threshold,))
    ledger = (settings.SQLITE_DIR / "provider_usage.db").resolve()
    with closing(sqlite3.connect(ledger.as_uri() + "?mode=rw", uri=True, timeout=2)) as db, db:
        db.execute("DELETE FROM calls WHERE ts < ?", (now - DAY,))
    # Never follow an archive link or remove unrelated logs/evaluation files.
    if folder.is_symlink() or not folder.is_dir():
        return
    for path in folder.iterdir():
        if (re.fullmatch(r"\d{4}-\d{2}-\d{2}\.jsonl", path.name) and not path.is_symlink()
                and path.is_file() and path.stat().st_mtime < now - 7 * DAY):
            path.unlink(missing_ok=True)


class Retention:
    def __init__(self):
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self.run, name="data-retention", daemon=True)

    def run(self):
        while not self.stop.wait(900):
            try:
                prune(time.time(), settings.PROJECT_ROOT / "run-logs" / "traces")
            except Exception as exc:
                log.error("Retention sweep failed (%s)", type(exc).__name__)

    def close(self):
        self.stop.set()
        self.worker.join(timeout=3)
