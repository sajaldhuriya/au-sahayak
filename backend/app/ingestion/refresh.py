"""Single-server refresh worker. Ingestion state remains the commit authority."""

import hashlib
import importlib.util
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

from app.config import browser_environment, settings
from app.ingestion.pdf_queue import prepare, read, write
from app.ingestion.browser_reader import BrowserReader
from app.ingestion.pipeline import run_ingestion_pipeline
from app.ingestion.qdrant_sync import QdrantSync
from app.schemas import EmbeddedChunk

logger = logging.getLogger(__name__)
index_lock = threading.Lock()


def now():
    return datetime.now(timezone.utc).isoformat()


def repair_missing(conn, records, delta, progress):
    """Include previously committed records with incomplete vector or parent storage."""
    progress(stage="Checking stored vectors")
    db = QdrantSync()
    progress(vector_total=db.client.count(db.collection_name, exact=True).count, vector_done=0)
    live = set()
    offset = None
    while True:
        points, offset = db.client.scroll(
            db.collection_name,
            limit=512,
            offset=offset,
            with_vectors=False,
            with_payload=False,
        )
        live.update(str(p.id) for p in points)
        progress(vector_done=len(live))
        if offset is None:
            break
    with sqlite3.connect(settings.PARENT_DB_PATH) as parents:
        stored = {r[0] for r in parents.execute("SELECT record_id FROM parent_chunks")}
    unchanged = {r.record_id: r for r in records}
    for r in delta.to_upsert:
        unchanged.pop(r.record_id, None)
    known = {row[0] for row in conn.execute("SELECT record_id FROM ingestion_state")}
    added = sum(r.record_id not in known for r in delta.to_upsert)
    modified = len(delta.to_upsert) - added
    for rid, raw in conn.execute(
        "SELECT record_id,point_ids_json FROM ingestion_state"
    ):
        ids = json.loads(raw)
        if rid in unchanged and ids and (rid not in stored or not live.issuperset(ids)):
            delta.to_upsert.append(unchanged[rid])
            delta.stale_point_ids.extend(ids)
            delta.unchanged_count -= 1
    progress(added=added, modified=modified, repairs=len(delta.to_upsert) - added - modified)


def embed_pending(model, children, db, progress):
    """Reuse matching Qdrant points and checkpoint unpublished batches across retries."""
    pending = []
    for i in range(0, len(children), 128):
        batch = children[i : i + 128]
        found = {
            str(p.id): p.payload
            for p in db.client.retrieve(
                db.collection_name,
                ids=[c.point_id for c in batch],
                with_vectors=False,
                with_payload=True,
            )
        }
        for c in batch:
            payload = found.get(c.point_id)
            if not payload or any(
                payload.get(k) != v
                for k, v in c.model_dump(exclude={"point_id", "lastmod"}).items()
            ):
                pending.append(c)
    folder = settings.STATE_DB_PATH.parent / "pending_embeddings"
    folder.mkdir(exist_ok=True)
    result = []
    generated = 0
    progress(stage="Embedding changes", total=len(pending), done=0, generated=0)
    for i in range(0, len(pending), 16):
        batch = pending[i : i + 16]
        paths = []
        missing = []
        for c in batch:
            digest = hashlib.sha256(
                json.dumps(
                    [settings.DENSE_MODEL_NAME, settings.SPARSE_MODEL_NAME, c.text],
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
            path = folder / (digest + ".json")
            if path.exists():
                result.append(EmbeddedChunk(chunk=c, **json.loads(path.read_text())))
            else:
                paths.append(path)
                missing.append(c)
        if missing:
            embedded = model.embed_chunks(missing, batch_size=16)
            if len(embedded) != len(missing):
                raise RuntimeError("Incomplete embedding batch")
            for path, item in zip(paths, embedded):
                write(path, item.model_dump(exclude={"chunk"}))
            result.extend(embedded)
        generated += len(missing)
        progress(done=len(result), generated=generated, reused=len(result)-generated)
    return result


class RefreshManager:
    def __init__(self, cache_path):
        self.cache_path = cache_path
        self.folder = settings.STATE_DB_PATH.parent
        self.path = self.folder / "refresh_status.json"
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.last_write = 0
        self.state = read(
            self.folder,
            self.path.name,
            {"status": "idle", "daily": False, "history": []},
        )
        if self.state["status"] == "running":
            self.finish("failed", "Interrupted. Retry to resume saved work.")

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def update(self, **values):
        with self.lock:
            if "stage" in values and self.state.get("stage") != values["stage"]:
                values["stage_started"] = now()
            self.state = {**self.state, **values}
            # The dashboard reads in-memory progress. Persist stage changes immediately
            # and throttle frequent counters so a transient lock cannot abort ingestion.
            if not ({"stage", "status", "daily"} & values.keys()) and time.monotonic()-self.last_write < 3:
                return
            self.last_write = time.monotonic()
            try:
                write(self.path, self.state)
                self.state.pop("save_warning", None)
            except OSError:
                logger.warning("Could not persist refresh progress", exc_info=True)
                self.state["save_warning"] = "Progress could not be saved. Check disk space and file permissions."

    def report(self, kind, url, reason, retained=False):
        with self.lock:
            detail = dict(kind=kind, url=url, reason=reason, retained=retained)
            self.update(issues=[*self.state.get("issues", []), detail])

    def schedule(self, enabled):
        with self.lock:
            self.update(daily=enabled, due=time.time() + 86400 if enabled else None)

    def start_scheduler(self):
        def loop():
            while not self.stop.wait(30):
                with self.lock:
                    if self.state.get("daily") and time.time() >= self.state["due"]:
                        self.start("Scheduled")

        threading.Thread(target=loop, name="refresh-clock", daemon=True).start()

    def close(self):
        self.stop.set()

    def start(self, source="Manual"):
        with self.lock:
            if not index_lock.acquire(False):
                return False
            try:
                self.state = {
                    k: v
                    for k, v in self.state.items()
                    if k in ("last_success", "history", "daily", "due")
                }
                self.update(
                    status="running",
                    stage="Reading sitemap",
                    started=now(),
                    source=source,
                    due=(time.time() + 86400 if source == "Scheduled" else self.state.get("due")),
                )
                threading.Thread(
                    target=self.run, name="knowledge-refresh", daemon=False
                ).start()
                return True
            except Exception:
                index_lock.release()
                raise

    def finish(self, status, stage):
        with self.lock:
            stamp = now()
            item = {**self.state, "finished": stamp, "status": status, "stage": stage}
            history = item.pop("history", [])
            self.update(
                finished=stamp,
                status=status,
                stage=stage,
                last_success=stamp
                if status in ("published", "unchanged")
                else self.state.get("last_success"),
                history=[item, *history[:9]],
            )

    def crawl(self, raw):
        python = settings.AU_SCRAPER_PYTHON or sys.executable
        if not settings.AU_SCRAPER_PYTHON and not importlib.util.find_spec("nodriver"):
            paths = os.pathsep.join(
                p for p in os.get_exec_path() if p and ".venv" not in p
            )
            python = shutil.which("python", path=paths) or python
        env = {**browser_environment(), "AU_REFRESH_DIR": str(raw), "PYTHONIOENCODING": "utf-8"}
        interactive = self.state["source"] == "Manual" and settings.AU_WEB_INTERACTIVE
        env["AU_REFRESH_INTERACTIVE"] = "1" if interactive else "0"
        command = [python, "-u", "-m", "admin_scraper.fast_au_scraper"]
        if self.state["source"] == "Scheduled":
            command.append("--force")
        with subprocess.Popen(
            command,
            cwd=settings.PROJECT_ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf8",
            errors="replace",
        ) as process:
            timer = threading.Timer(3600, process.kill)
            timer.start()
            try:
                for line in process.stdout:
                    if line.startswith("AU_REFRESH "):
                        event = json.loads(line[11:])
                        if "issue" in event:
                            self.report("Page", **event["issue"])
                            continue
                        if "pages" in event:
                            event["stage"] = "Checking AU pages"
                        self.update(**event)
                    elif "No live sitemap" in line and not self.state.get("crawl_error"):
                        self.update(crawl_error="No readable AU sitemap was returned.")
                    elif "ModuleNotFoundError:" in line:
                        self.update(crawl_error="Crawler dependencies are missing. Check the scraper environment.")
                    if self.stop.is_set():
                        process.kill()
                        break
                if process.wait() or not self.state.get("pages"):
                    raise RuntimeError("Crawl failed")
            finally:
                timer.cancel()

    def run(self):
        from app.observability import turn_trace,span,event
        from uuid import uuid4
        with turn_trace(uuid4().hex,operation="AU refresh"), span("ingest.refresh"):
            try:
                self._run()
            finally:
                event("ingest.result",self.state.get("status","unknown"),count=self.state.get("pages",0))

    def _run(self):
        try:
            raw = settings.RAW_JSON_PATH.parent
            if not (
                settings.RAW_JSON_PATH.is_file()
                and settings.STATE_DB_PATH.is_file()
                and settings.PARENT_DB_PATH.is_file()
                and (raw / "pdf_selection.json").is_file()
                and self.folder == raw.parent == settings.PARENT_DB_PATH.parent
            ):
                self.finish("failed", "Check the active index and its source paths.")
                return
            if not json.loads(settings.RAW_JSON_PATH.read_text(encoding="utf-8")) or not read(
                raw, "pdf_selection.json", {}
            ):
                self.finish("failed", "Empty source snapshot. Check the active index.")
                return
            try:
                from app.observability import span
                with span("tool.au_crawl"):
                    self.crawl(raw)
            except (RuntimeError, OSError):
                logger.exception("Live crawl unavailable, checking saved sources")
                self.update(crawl_failed=True)
            if self.stop.is_set():
                raise InterruptedError()
            self.update(stage="Checking PDFs", pdf_checked=0, pdf_failed=0)

            def checked(count, status, total):
                if self.stop.is_set():
                    raise InterruptedError()
                self.update(
                    pdf_checked=count, pdf_total=total,
                    pdf_failed=self.state["pdf_failed"] + int(bool(count) and status != "ready"),
                )

            interactive = self.state["source"] == "Manual" and settings.AU_WEB_INTERACTIVE
            with span("tool.pdf_queue"), BrowserReader(interactive) as reader:
                prepare(raw, limit=10000, preserve_verified=True, progress=checked,
                        reader=reader, report=self.report)
            self.update(stage="Extracting documents")
            stats = run_ingestion_pipeline(
                cache_path=self.cache_path, progress=self.update
            )
            self.update(stats=stats.model_dump())
            for path in (self.folder / "pending_embeddings").glob("*.json"):
                path.unlink(missing_ok=True)
            if self.state.get("crawl_failed"):
                self.finish("partial", self.state.get("crawl_error", "Live crawl failed.") + " Checked saved sources only.")
            elif (
                self.state.get("failed_pages")
                or self.state["pdf_failed"]
                or self.state.get("missing_pages")
            ):
                self.finish(
                    "partial",
                    "Updated available sources. Check skipped pages and PDFs.",
                )
            elif stats.processed_records or stats.deleted_records:
                self.finish("published", "Changes indexed")
            else:
                self.finish("unchanged", "Already up to date")
        except Exception as exc:
            logger.exception("Staff refresh failed")
            reason = ("File access denied. Check file locks and write permissions."
                      if isinstance(exc, PermissionError) else
                      f"{type(exc).__name__}. Check backend.err.log before retrying.")
            self.finish("failed", self.state["stage"] + " failed. " + reason)
        finally:
            index_lock.release()
