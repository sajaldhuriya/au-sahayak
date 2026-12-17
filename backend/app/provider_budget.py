"""Live provider admission. Only counts, time and provider names reach disk."""
import logging
import sqlite3
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar

from app.config import settings

logger = logging.getLogger(__name__)
# USD per million tokens, using Flash peak rates. Reserve at cache-miss prices.
FLASH_NANO = (300, 6, 1200)
FLASH_RATES = tuple(rate / 1000 for rate in FLASH_NANO)
_current = ContextVar("provider_reservation", default=None)
_live = None


class BudgetBlocked(Exception):
    pass


class Ledger:
    def __init__(self, path, cfg=settings, clock=time.time):
        self.path = path
        self.clock = clock
        self.limits = {
            "deepseek": {"rpm": cfg.DEEPSEEK_RPM, "requests": cfg.DEEPSEEK_DAILY_REQUESTS,
                         "nano_usd": cfg.DEEPSEEK_DAILY_CENTS * 10_000_000},
            "groq": {"rpm": cfg.GROQ_RPM, "requests": cfg.GROQ_DAILY_REQUESTS,
                     "tpm": cfg.GROQ_TPM, "tokens": cfg.GROQ_DAILY_TOKENS},
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS calls(
                id INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT, ts REAL,
                tokens INTEGER, nano_usd INTEGER, pending INTEGER)""")
            db.execute("CREATE INDEX IF NOT EXISTS provider_time ON calls(provider,ts)")

    def connect(self):
        return sqlite3.connect(self.path, timeout=2)

    @staticmethod
    def totals(db, provider, now):
        day = int(now // 86400) * 86400
        row = db.execute("""
            SELECT COUNT(*) FILTER (WHERE ts > ?), COUNT(*) FILTER (WHERE ts >= ?),
                   SUM(tokens) FILTER (WHERE ts > ?), SUM(tokens) FILTER (WHERE ts >= ?),
                   SUM(nano_usd) FILTER (WHERE ts >= ?), SUM(pending) FILTER (WHERE ts >= ?)
            FROM calls WHERE provider=? AND ts >= ?
        """, (now-60, day, now-60, day, day, day, provider, min(day, now-60))).fetchone()
        return dict(zip(("rpm", "requests", "tpm", "tokens", "nano_usd", "pending"),
                        (x or 0 for x in row)))

    def reserve(self, provider, inputs, outputs):
        tokens = inputs + outputs
        cost = flash_cost(inputs, outputs) if provider == "deepseek" else 0
        extra = dict(rpm=1, requests=1, tpm=tokens, tokens=tokens, nano_usd=cost)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = self.clock()
            db.execute("DELETE FROM calls WHERE ts < ?", (now - 86400,))
            used = self.totals(db, provider, now)
            for key, limit in self.limits[provider].items():
                if used[key] + extra[key] > limit:
                    logger.warning("Provider request blocked: %s %s limit", provider, key)
                    raise BudgetBlocked(key)
            for key, limit in self.limits[provider].items():
                if used[key]*100 < limit*80 <= (used[key]+extra[key])*100:
                    logger.warning("Provider reservation reached 80%% of %s %s", provider, key)
            return db.execute("INSERT INTO calls(provider,ts,tokens,nano_usd,pending) VALUES(?,?,?,?,1)",
                              (provider, now, tokens, cost)).lastrowid

    def settle(self, row, provider, inputs, outputs, cached):
        cost = flash_cost(inputs, outputs, cached) if provider == "deepseek" else 0
        with closing(self.connect()) as db, db:
            db.execute("UPDATE calls SET tokens=?, nano_usd=?, pending=0 WHERE id=? AND pending=1",
                       (inputs + outputs, cost, row))

    def snapshot(self):
        result = {}
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            now = self.clock()
            for name, limits in self.limits.items():
                used = self.totals(db, name, now)
                alerts = [k for k, limit in limits.items() if used[k]*100 >= limit*80]
                result[name] = dict(used=used, limits=limits, alerts=alerts)
        return result


def flash_cost(inputs, outputs, cached=0):
    # Integer nanodollars avoid cumulative rounding across calls.
    miss, hit, output = FLASH_NANO
    return (inputs-cached)*miss + cached*hit + outputs*output


def start():
    global _live
    _live = Ledger(settings.SQLITE_DIR / "provider_usage.db")


def stop():
    global _live
    _live = None


def snapshot():
    try:
        return _live.snapshot() if _live else {}
    except sqlite3.Error:
        return {}


@contextmanager
def admission(provider, inputs, outputs):
    # Only the FastAPI lifespan enables live limits. Offline experiments stay isolated.
    ledger = _live
    if ledger is None:
        yield
        return
    try:
        row = ledger.reserve(provider, inputs, outputs)
    except sqlite3.Error:
        logger.error("Provider ledger unavailable. Blocking outbound requests.")
        raise BudgetBlocked("storage") from None
    token = _current.set((ledger, row, provider))
    try:
        yield
    finally:
        _current.reset(token)


def record_usage(inputs, outputs, cached):
    reservation = _current.get()
    if reservation:
        ledger, row, provider = reservation
        try:
            ledger.settle(row, provider, inputs, outputs, cached)
        except (sqlite3.Error, OverflowError):
            logger.warning("Token reconciliation failed. Keeping the original reservation.")
