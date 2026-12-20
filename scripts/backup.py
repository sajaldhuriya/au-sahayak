"""Create or recheck a private V3 recovery set. No in-place restore commands."""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

import httpx

from migrate_knowledge import ROOT, DATA, TABLES, links, pg, sha, sql, load_knowledge
from verify_snapshot import COLLECTION, CONTAINER, SOURCE, docker, fingerprint, info, restore_empty

sys.path.insert(0, str(ROOT / "backend"))
from app.config import settings

HOME = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AU-Sahayak/backups/v3"
STORES = ("PARENT_DB_PATH", "STATE_DB_PATH", "CACHE_DB_PATH", "SESSION_DB_PATH",
          "SUPPORT_DB_PATH", "TELEMETRY_DB_PATH")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def files():
    require(settings.AU_ENV == "local" and settings.OPERATIONAL_DB == "sqlite"
            and settings.QDRANT_COLLECTION == COLLECTION and settings.QDRANT_URL.rstrip("/") == SOURCE,
            "Expected the local SQLite V3 profile")
    stores = [getattr(settings, k) for k in STORES] + [settings.SQLITE_DIR / "provider_usage.db"]
    require(stores[:3] == [DATA / n for n in ("parent_chunks.db", "ingestion_state.db", "semantic_cache.db")]
            and settings.RAW_JSON_PATH.parent == DATA / "raw", "Unexpected V3 paths")
    status = DATA / "refresh_status.json"
    require(json.loads(status.read_text(encoding="utf8"))["status"] != "running"
            and not settings.STATE_DB_PATH.with_suffix(".publication.json").exists(),
            "Wait for refresh or publication recovery")
    paths = [*stores, status, DATA / "fingerprint.txt", settings.RAW_JSON_PATH]
    for db in stores:
        journal = Path(str(db) + "-journal")
        require(not journal.exists() or not journal.stat().st_size, "Close SQLite writers")
        wal = Path(str(db) + "-wal")
        if wal.is_file():
            paths.append(wal)
    paths.extend(p for p in (DATA / "raw").rglob("*") if p.is_file() and p.suffix in {".json", ".pdf"})
    return {p.resolve().relative_to(ROOT / "data").as_posix(): p for p in paths}


def inventory():
    return {k: sha(p) for k, p in files().items()}


def copy_db(source, target):
    # Open only a private copy, including any committed WAL pages. Even read-only
    # SQLite connections may otherwise create shared-memory files on the source.
    with tempfile.TemporaryDirectory(dir=target.parent) as scratch:
        tmp = Path(scratch) / source.name
        shutil.copyfile(source, tmp)
        wal = Path(str(source) + "-wal")
        if wal.exists():
            shutil.copyfile(wal, str(tmp) + "-wal")
        with closing(sqlite3.connect(tmp)) as src, closing(sqlite3.connect(target)) as dest:
            src.backup(dest)
            require(list(src.iterdump()) == list(dest.iterdump()), "SQLite logical copy differs")


def check_sqlite(folder):
    tables, counts = {}, {}
    for path in sorted(folder.rglob("*.db")):
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
            require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                    and not db.execute("PRAGMA foreign_key_check").fetchone(), "Invalid SQLite restore")
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                if name.startswith("sqlite_"):
                    continue
                identifier = '"' + name.replace('"', '""') + '"'
                counts[name] = db.execute("SELECT count(*) FROM " + identifier).fetchone()[0]
                if TABLES.get(name) == path.name:
                    tables[name] = sorted(db.execute("SELECT * FROM " + identifier))
                if name == "semantic_cache_revision":
                    row = db.execute("SELECT revision FROM semantic_cache_revision WHERE id=1").fetchone()
                    require(row and not row[0].startswith("pending-"), "Unfinished cache publication")
    required = set(TABLES) | {"widget_sessions", "widget_turns", "ticket_clusters", "telemetry_events",
                              "semantic_cache", "semantic_cache_revision", "calls"}
    require(required <= counts.keys() and tables.keys() == TABLES.keys(), "Missing SQLite tables")
    return tables, counts


@contextmanager
def postgres(image):
    cid = subprocess.check_output(["docker","run","-d","--rm","--network","none","--pull=never",
                                   "-e","POSTGRES_PASSWORD",image], text=True,
                                  env={**os.environ,"POSTGRES_PASSWORD":os.urandom(24).hex()}).strip()
    try:
        pg(cid,"sh","-ec","until pg_isready -h 127.0.0.1 -U postgres -q; do sleep 1; done")
        yield cid
    finally:
        docker("stop",cid)


def restore_pg(image, dump, rows):
    with postgres(image) as cid:
        sql(cid, "CREATE DATABASE recovery TEMPLATE template0;")
        pg(cid, "pg_restore","-U","postgres","--no-owner","--exit-on-error","--single-transaction",
           "-d","recovery",data=dump.read_bytes())
        restored = {}
        for name, expected in rows.items():
            data = sql(cid, f"SELECT row_to_json(t) FROM {name} t;", "recovery")
            restored[name] = [json.loads(line) for line in data.splitlines()]
            require(sorted(tuple(row.values()) for row in restored[name]) == expected, "PostgreSQL mismatch")
    print("PostgreSQL rows verified", {k: len(v) for k,v in restored.items()}, flush=True)
    return restored


def checksums(folder):
    return {p.relative_to(folder).as_posix(): sha(p) for p in folder.rglob("*")
            if p.is_file() and p != folder / "manifest.json"}


def verify(folder, manifest):
    require(checksums(folder) == manifest["checksums"], "Backup changed or incomplete")
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "data"
        shutil.copytree(folder / "data", copy)
        for name, digest in manifest["checksums"].items():
            if name.startswith("data/"):
                require(sha(Path(tmp) / name) == digest, "File restoration mismatch")
        rows, counts = check_sqlite(copy)
    print("SQLite tables verified", counts, flush=True)
    tables = restore_pg(manifest["postgres_image"], folder / "knowledge.pgdump", rows)
    cid = docker("run","-d","--rm","--pull=never","-p","127.0.0.1::6333","-v","/qdrant/storage",
                 "-e","QDRANT__TELEMETRY_DISABLED=true",manifest["image"])
    try:
        addr = docker("port", cid, "6333/tcp")
        require(addr.startswith("127.0.0.1:") and not addr.endswith(":6339"), "Unexpected port")
        with httpx.Client(base_url="http://"+addr, timeout=300, trust_env=False) as dest:
            restore_empty(dest, folder/"vectors.snapshot", manifest["checksums"]["vectors.snapshot"])
            require(list(info(dest)) == manifest["schema"], "Vector schema mismatch")
            result = links(dest, manifest, tables)
    finally:
        docker("stop",cid)
    print("Verified",result,flush=True)
    return dict(result, sqlite_rows=counts)


def create():
    before = inventory()
    image = docker("inspect","--format","{{.Image}}",CONTAINER)
    with httpx.Client(base_url=SOURCE, timeout=300, trust_env=False) as source:
        schema = list(info(source))
        size = schema[1]["vectors"]["dense"]["size"]
        digest = fingerprint(source, schema[0], size)
    for report in sorted(HOME.glob(COLLECTION+"-*.verified.json"), reverse=True):
        meta = json.loads(report.read_text(encoding="utf8"))
        archive = report.with_suffix("").with_suffix(".snapshot")
        if (meta["verified"] and meta["image"] == image and meta["records_sha256"] == digest
                and archive.is_file() and sha(archive) == meta["snapshot_sha256"]):
            break
    else:
        raise RuntimeError("No matching verified snapshot. Complete Step 14 for the new revision first.")
    folder = HOME / datetime.now(timezone.utc).strftime("set-%Y%m%dT%H%M%S%fZ")
    folder.mkdir(mode=0o700)
    print("Creating",folder,flush=True)
    shutil.copyfile(archive, folder/"vectors.snapshot")
    require(sha(folder/"vectors.snapshot") == meta["snapshot_sha256"], "Snapshot copy mismatch")
    for name, path in files().items():
        if name.endswith("-wal"):
            continue
        target = folder/"data"/name
        target.parent.mkdir(parents=True,exist_ok=True)
        if path.suffix == ".db":
            copy_db(path,target)
        else:
            shutil.copyfile(path,target)
            require(sha(target) == before[name], "Source changed during copy")
    rows, _ = check_sqlite(folder/"data")
    compose = (ROOT/"compose.production.yaml").read_text(encoding="utf8")
    pg_image = next(line.strip().split()[1] for line in compose.splitlines()
                    if line.strip().startswith("image: postgres:"))
    with postgres(pg_image) as cid:
        load_knowledge(cid,rows)
        dump = pg(cid,"pg_dump","-U","postgres","-Fc","postgres")
        (folder/"knowledge.pgdump").write_bytes(dump)
    manifest = dict(schema=schema, image=image, postgres_image=pg_image, points=schema[0],
                    dense_dimension=size, records_sha256=digest, checksums=checksums(folder))
    verified = verify(folder,manifest)
    require(before == inventory(), "Local files changed. Pause writers and retry.")
    with httpx.Client(base_url=SOURCE, timeout=300, trust_env=False) as source:
        require(list(info(source)) == schema and fingerprint(source,schema[0],size) == digest,
                "Live collection changed during verification")
    manifest.update(verified, verified_at=datetime.now(timezone.utc).isoformat())
    path = folder/"manifest.json"
    with path.open("x",encoding="utf8") as out:
        json.dump(manifest,out,indent=2)
    print("Verified recovery set",path,"SHA256",sha(path))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path, help="Trusted recovery set directory")
    args = parser.parse_args()
    if args.verify:
        folder = args.verify.resolve()
        verify(folder, json.loads((folder/"manifest.json").read_text(encoding="utf8")))
    else:
        create()
