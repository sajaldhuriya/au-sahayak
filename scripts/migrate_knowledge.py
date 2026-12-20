"""Rehearse V3 migration into isolated PostgreSQL, then prove the dump restores."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

import httpx

from verify_snapshot import COLLECTION, docker, fingerprint, info, restore_empty

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/indexes/v2_cpu"
TABLES = {"parent_chunks": "parent_chunks.db", "ingestion_state": "ingestion_state.db",
          "cache_publication": "ingestion_state.db"}
DDL = """
CREATE TABLE ingestion_state (
    record_id text PRIMARY KEY, url text NOT NULL, content_hash text NOT NULL,
    point_ids_json text NOT NULL CHECK (jsonb_typeof(point_ids_json::jsonb) = 'array'),
    updated_at text NOT NULL
);
CREATE TABLE parent_chunks (
    parent_id text PRIMARY KEY, record_id text NOT NULL REFERENCES ingestion_state(record_id),
    url text NOT NULL, base_url text NOT NULL, category text NOT NULL, sub_topic text NOT NULL,
    title text NOT NULL, full_text text NOT NULL, documents_json text NOT NULL
);
CREATE INDEX idx_parent_record_id ON parent_chunks(record_id);
CREATE TABLE cache_publication (id bigint PRIMARY KEY, token text NOT NULL);
"""


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def source_hashes():
    files = set(TABLES.values())
    for name in files:
        for suffix in ("-wal", "-journal"):
            path = DATA / (name + suffix)
            if path.exists() and path.stat().st_size:
                raise RuntimeError("Pause ingestion and close SQLite writers before migrating")
    return {name: sha(DATA / name) for name in sorted(files)}


def read_copies(folder, hashes):
    rows = {}
    for name, digest in hashes.items():
        copy = folder / name
        shutil.copyfile(DATA / name, copy)
        if sha(copy) != digest:
            raise RuntimeError("SQLite changed during copy")
        db = sqlite3.connect(copy.as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError(f"SQLite integrity check failed: {name}")
            for table, filename in TABLES.items():
                if filename == name:
                    rows[table] = sorted(db.execute(f"SELECT * FROM {table}"))
        finally:
            db.close()
    return rows


def pg(cid, *args, data=b""):
    return subprocess.run(["docker", "exec", "-i", cid, *args], input=data,
                          stdout=subprocess.PIPE, check=True, timeout=180).stdout


def sql(cid, statement, database="postgres"):
    return pg(cid, "psql", "-XqAt", "-U", "postgres", "-d", database,
              "-v", "ON_ERROR_STOP=1", data=statement.encode())


def load_knowledge(cid, rows):
    stream = io.StringIO(newline="")
    stream.write("BEGIN;\n" + DDL)
    for table in ("ingestion_state", "parent_chunks", "cache_publication"):
        stream.write(f"COPY {table} FROM STDIN WITH (FORMAT csv);\n")
        csv.writer(stream, quoting=csv.QUOTE_ALL, lineterminator="\n").writerows(rows[table])
        stream.write("\\.\n")
    stream.write("COMMIT;\n")
    sql(cid, stream.getvalue())


def migrate(cid, rows):
    load_knowledge(cid, rows)
    dump = pg(cid, "pg_dump", "-U", "postgres", "-Fc", "postgres")
    sql(cid, "CREATE DATABASE restored;")
    pg(cid, "pg_restore", "-U", "postgres", "--no-owner", "--exit-on-error",
       "--single-transaction", "-d", "restored", data=dump)
    restored = {}
    for table, expected in rows.items():
        output = sql(cid, f"SELECT row_to_json(t) FROM {table} AS t;", "restored")
        records = [json.loads(line) for line in output.splitlines()]
        if sorted(tuple(row.values()) for row in records) != expected:
            raise RuntimeError(f"Full row mismatch in {table}")
        restored[table] = records
        print(f"{table}: {len(records)} rows matched after pg_restore", flush=True)
    return dump, restored


def links(client, report, tables):
    parents = {p["parent_id"]: p for p in tables["parent_chunks"]}
    expected = {}
    empty = 0
    for row in tables["ingestion_state"]:
        ids = json.loads(row["point_ids_json"])
        if not ids:
            empty += 1
        for idx, key in enumerate(ids):
            if key in expected:
                raise RuntimeError(f"Duplicate ingestion reference: {key}")
            expected[key] = (row["record_id"], idx)
    used = set()

    def check(point):
        key, payload = point["id"], point["payload"]
        parent = parents.get(payload["parent_id"])
        if (not parent or not parent["full_text"].strip()
                or expected.pop(key, None) != (payload["record_id"], payload["chunk_index"])
                or any(parent[k] != payload[k] for k in ("record_id", "url", "base_url"))
                or hashlib.sha256(payload["text"].encode()).hexdigest()[:16] != payload["content_hash"]):
            raise RuntimeError(f"Broken point or parent mapping: {key}")
        used.add(parent["parent_id"])

    count, params, _ = info(client)
    if count != report["points"] or params["vectors"]["dense"]["size"] != report["dense_dimension"]:
        raise RuntimeError("Unexpected Qdrant collection")
    digest = fingerprint(client, count, report["dense_dimension"], visit=check)
    if digest != report["records_sha256"] or expected or used != set(parents):
        raise RuntimeError("Snapshot mismatch, stale references or unlinked parents")
    return {"verified_links": count, "records_sha256": digest, "parents_used": len(used),
            "records_without_children": empty, "stale_references": 0, "missing_parents": 0}


def main():
    directory = Path(os.environ["LOCALAPPDATA"]) / "AU-Sahayak/backups/v3"
    reports = list(directory.glob(COLLECTION + "-*.verified.json"))
    report_path = Path(sys.argv[1]) if len(sys.argv) == 2 else max(reports, key=lambda p: p.stat().st_mtime)
    report = json.loads(report_path.read_text(encoding="utf8"))
    archive = report_path.with_name(report["snapshot"])
    if (not report["verified"] or report["collection"] != COLLECTION
            or sha(archive) != report["snapshot_sha256"]):
        raise RuntimeError("Expected a verified Step 14 archive")
    output = archive.with_suffix(".pgdump")
    manifest = archive.with_suffix(".knowledge.json")
    if output.exists() or manifest.exists():
        raise FileExistsError("Already exported. Keep the pair and run Step 14 for a new revision.")
    compose = (ROOT / "compose.production.yaml").read_text(encoding="utf8")
    pg_image = next(line.split("image: ")[1].strip() for line in compose.splitlines()
                    if line.strip().startswith("image: postgres:"))
    hashes = source_hashes()
    with tempfile.TemporaryDirectory() as folder:
        rows = read_copies(Path(folder), hashes)
    # PostgreSQL has no network interfaces beyond loopback and no published ports.
    pg_id = subprocess.check_output(["docker", "run", "-d", "--rm", "--network", "none", "--pull=never",
                   "-e", "POSTGRES_PASSWORD", pg_image], text=True,
                   env={**os.environ, "POSTGRES_PASSWORD": os.urandom(24).hex()}).strip()
    try:
        pg(pg_id, "sh", "-ec", "until pg_isready -h 127.0.0.1 -U postgres -q; do sleep 1; done")
        dump, restored = migrate(pg_id, rows)
    finally:
        docker("stop", pg_id)
    image = docker("inspect", "--format", "{{.Image}}", "au-sahayak-qdrant-v3")
    if image != report["image"]:
        raise RuntimeError("Use the same Qdrant image as Step 14")
    cid = docker("run", "-d", "--rm", "--pull=never", "-p", "127.0.0.1::6333",
                 "-v", "/qdrant/storage", "-e", "QDRANT__TELEMETRY_DISABLED=true", image)
    try:
        addr = docker("port", cid, "6333/tcp")
        if not addr.startswith("127.0.0.1:") or addr.endswith(":6339"):
            raise RuntimeError("Invalid temporary Qdrant endpoint")
        with httpx.Client(base_url="http://" + addr, timeout=300, trust_env=False) as client:
            restore_empty(client, archive, report["snapshot_sha256"])
            result = links(client, report, restored)
    finally:
        docker("stop", cid)
    if hashes != source_hashes():
        raise RuntimeError("Source changed. Retry with a consistent revision.")
    result.update(sqlite_sha256=hashes, postgres_image=pg_image, dump=output.name,
                  dump_sha256=hashlib.sha256(dump).hexdigest(), snapshot=archive.name,
                  snapshot_sha256=report["snapshot_sha256"], rows={t: len(v) for t, v in rows.items()})
    with output.open("xb") as f:
        f.write(dump)
    if sha(output) != result["dump_sha256"]:
        raise RuntimeError("Dump checksum mismatch")
    with manifest.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=2)
    print(manifest, result["verified_links"], "links verified")


if __name__ == "__main__":
    main()
