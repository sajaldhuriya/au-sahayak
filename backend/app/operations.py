"""Short transactions for widget, ticket, cache and telemetry stores only."""
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from app.config import settings


def postgres():
    return settings.OPERATIONAL_DB == "postgres"


class _Postgres:
    """Bind the stores' positional placeholders using psycopg, never interpolate values."""

    def __init__(self, conn):
        self.conn = conn

    def execute(self, statement, args=None):
        if args is None:
            return self.conn.execute(statement)
        return self.conn.execute(statement.replace("?", "%s"), args)

    def executescript(self, ddl):
        self.conn.execute(ddl)


@contextmanager
def operational(path: Path, *, write=None, mappings=False, wal=False):
    """The optional write scope serializes read-modify-write cycles per store."""
    if not postgres():
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as conn, conn:
            if mappings:
                conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            if wal:
                conn.execute("PRAGMA journal_mode = WAL")
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
        return

    import psycopg
    from psycopg.rows import dict_row, tuple_row

    try:
        with psycopg.connect(
            host=settings.POSTGRES_HOST, port=settings.POSTGRES_PORT,
            dbname=settings.POSTGRES_DB, user="au_runtime",
            password=settings.POSTGRES_APP_PASSWORD.get_secret_value(),
            options="-c search_path=operations -c statement_timeout=15000 -c lock_timeout=5000",
            connect_timeout=5, row_factory=dict_row if mappings else tuple_row,
        ) as conn:
            if write:
                conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (write,))
            yield _Postgres(conn)
    except psycopg.Error as exc:
        # Existing API handlers treat operational store outages as database errors.
        raise StorageError(f"PostgreSQL operation failed ({exc.sqlstate or 'connection'})") from exc


class StorageError(RuntimeError):
    pass


DATABASE_ERRORS = (sqlite3.Error, StorageError)
