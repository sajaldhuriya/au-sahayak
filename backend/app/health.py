"""Read-only dependency checks. Never call a model."""
from contextlib import closing
import logging
import sqlite3
import threading
import time

from app.config import settings
from app import provider_budget
from app.operations import operational, postgres

log = logging.getLogger(__name__)
INTERVAL = 15
STALE = 60


def sqlite_read(path, query):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)) as db:
        return db.execute(query).fetchone()


def operations_ready():
    # Check actual application tables with the runtime identity.
    queries = (
        (settings.SESSION_DB_PATH, "SELECT id FROM widget_sessions LIMIT 1"),
        (settings.SESSION_DB_PATH, "SELECT id FROM widget_turns LIMIT 1"),
        (settings.SUPPORT_DB_PATH, "SELECT cluster_id FROM ticket_clusters LIMIT 1"),
        (settings.TELEMETRY_DB_PATH, "SELECT id FROM telemetry_events LIMIT 1"),
        (settings.CACHE_DB_PATH, "SELECT cache_id FROM semantic_cache LIMIT 1"),
        (settings.CACHE_DB_PATH, "SELECT revision FROM semantic_cache_revision WHERE id=1"),
    )
    if postgres():
        with operational(settings.CACHE_DB_PATH) as db:
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout = '2s'")
            for _, query in queries:
                row = db.execute(query).fetchone()
    else:
        for path, query in queries:
            row = sqlite_read(path, query)
    return bool(row and row[0])


def vectors_ready(searcher):
    collection = searcher.client.get_collection(searcher.collection_name)
    return (collection.status.value in {"green", "yellow"}
            and (collection.points_count or 0) > 0
            and {"dense"} <= collection.config.params.vectors.keys()
            and "sparse" in (collection.config.params.sparse_vectors or {}))


class Monitor:
    def __init__(self, nodes):
        self.nodes = nodes
        self.checks = {
            "vectors": lambda: vectors_ready(nodes.retriever.searcher),
            "parents": lambda: sqlite_read(settings.PARENT_DB_PATH,
                                          "SELECT parent_id FROM parent_chunks LIMIT 1"),
            "ingestion": lambda: sqlite_read(settings.STATE_DB_PATH,
                                            "SELECT record_id FROM ingestion_state LIMIT 1"),
            "operations": operations_ready,
            "ledger": provider_budget.snapshot,
        }
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="dependency-monitor")
        self.last = (None, {}, {})
        self.previous_alerts = set()

    def check(self):
        checks = {}
        budgets = {}
        for name, probe in self.checks.items():
            for attempt in range(2):
                try:
                    value = probe()
                    checks[name] = bool(value)
                    if name == "ledger":
                        budgets = value or {}
                except Exception:
                    # Errors can include connection details. Report only the subsystem.
                    checks[name] = False
                if checks[name] or attempt or self.stop_event.wait(0.25):
                    break
        self.last = (time.monotonic(), checks, budgets)
        alerts = set(self.report()["alerts"])
        for key in sorted(alerts - self.previous_alerts):
            log.warning("Service alert: %s", key)
        for key in sorted(self.previous_alerts - alerts):
            log.info("Service alert cleared: %s", key)
        self.previous_alerts = alerts

    def _run(self):
        while not self.stop_event.wait(INTERVAL):
            try:
                self.check()
            except Exception:
                log.error("Health monitor cycle failed")

    def start(self):
        self.check()
        self.thread.start()

    def close(self):
        self.stop_event.set()
        self.thread.join(timeout=3)

    def report(self):
        checked, checks, budgets = self.last
        age = None if checked is None else int(time.monotonic() - checked)
        alerts = [name for name in self.checks if not checks.get(name)]
        if age is None or age >= STALE:
            alerts.append("stale")
        critical = any(name != "ingestion" for name in alerts)
        nodes = self.nodes
        route = "local"
        providers = {}
        for role, name, configured, provider in (
            ("primary", nodes._primary_name, nodes.llm is not None, nodes.provider),
            ("fallback", nodes._backup_name, bool(nodes._backup), "groq"),
        ):
            if not configured:
                alerts.append(role + "_unconfigured")
                continue
            state = nodes.health.status(name)
            budget = budgets.get(provider)
            if not budget or any(budget["used"][k] >= limit for k, limit in budget["limits"].items()):
                state = "limited"
            providers[role] = state
            if state != "eligible":
                alerts.append(role + "_" + state)
            if route == "local" and state in {"eligible", "awaiting_trial", "trial"}:
                route = role
        preview = (settings.AU_ENV=="local" and settings.AU_LOCAL_EXCERPTS
                   and nodes.llm is None and not nodes._backup)
        if route == "local" and not preview:
            critical = True
        if preview:
            alerts=[a for a in alerts if a not in {"primary_unconfigured","fallback_unconfigured"}]
        status = "unavailable" if critical else "degraded" if alerts else "ok"
        return dict(status=status, checks=checks, age_seconds=age, alerts=alerts,
                    providers=providers, llm_route=route, read_only_preview=preview)
