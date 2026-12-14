"""Local-only knowledge snapshots. Run from backend with python -m evaluation.baseline."""
import argparse
import importlib.metadata
import json
import platform
import shutil
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from .core.storage import DEFAULT_ROOT, digest, identifier, write_json

ROOT = DEFAULT_ROOT.parents[1]
BASE = DEFAULT_ROOT / "baselines"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def verify(folder):
    hashes = json.loads((folder / "checksums.json").read_text())
    for name, expected in hashes.items():
        path = (folder / name).resolve()
        if not path.is_relative_to(folder.resolve()) or digest(path) != expected:
            raise ValueError(f"Invalid backup: {name}")
    ids = set()
    for name in ("parent_chunks.db", "ingestion_state.db"):
        with sqlite3.connect((folder / "knowledge/sqlite" / name).as_uri()+"?mode=ro", uri=True) as db:
            if db.execute("pragma integrity_check").fetchone()[0] != "ok":
                raise ValueError(name)
            if name == "ingestion_state.db":
                for row in db.execute("select point_ids_json from ingestion_state"):
                    ids.update(json.loads(row[0]))
            elif db.execute("select count(*) from parent_chunks where record_id like 'staff_kb_%'").fetchone()[0]:
                raise ValueError("Staff data requires separate privacy review")
        db.close()
    manifest = json.loads((folder / "manifest.json").read_text())
    if len(ids) != manifest["points"]:
        raise ValueError("Inconsistent vector count")
    return manifest


def capture(version, folder, snapshot=None):
    from app.config import settings
    if folder.exists():
        raise FileExistsError(folder)
    commit = git("rev-parse", "HEAD")
    if git("status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Commit tracked changes before freezing")
    if settings.QDRANT_COLLECTION != "au_bank_rag":
        raise ValueError("Expected the local AU index")
    raw = ROOT / "data/raw"
    paths = [raw / n for n in ("au_bank_rag_clean.json", "au_sitemap_complete.json", "official_source_documents.json")]
    paths.extend((raw / "pdf_cache").glob("*.pdf"))
    before = {p: digest(p) for p in paths}
    BASE.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=BASE) as tmp:
        out = Path(tmp) / version
        knowledge = out / "knowledge"
        for p in paths:
            target = knowledge / "raw" / p.relative_to(raw)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, target)
        (knowledge / "sqlite").mkdir()
        for name in ("parent_chunks.db", "ingestion_state.db"):
            src = ROOT / "data/sqlite" / name
            with sqlite3.connect(src.as_uri()+"?mode=ro", uri=True) as reader, sqlite3.connect(knowledge/"sqlite"/name) as writer:
                reader.backup(writer)
            reader.close()
            writer.close()
        with httpx.Client(base_url="http://127.0.0.1:6333", trust_env=False, timeout=900) as client:
            base = "/collections/au_bank_rag"
            info = client.get(base).raise_for_status().json()["result"]
            server = client.get("/").raise_for_status().json()["version"]
            if snapshot:
                available = client.get(base+"/snapshots").raise_for_status().json()["result"]
                snap = next((item for item in available if item["name"] == snapshot), None)
                if not snap:
                    raise ValueError("Requested snapshot is not ready or does not exist")
            else:
                snap = client.post(base+"/snapshots").raise_for_status().json()["result"]
            path = knowledge / "au_bank_rag.snapshot"
            with client.stream("GET", base+"/snapshots/"+snap["name"]) as response:
                response.raise_for_status()
                with path.open("xb") as dest:
                    for chunk in response.iter_bytes():
                        dest.write(chunk)
            if path.stat().st_size != snap["size"] or (snap.get("checksum") and digest(path) != snap["checksum"]):
                raise ValueError("Snapshot download mismatch")
            write_json(out/"collection.json", info["config"])
        if any(digest(p)!=h for p,h in before.items()):
            raise ValueError("Raw data changed during capture")
        keys = ("DENSE_MODEL_NAME", "SPARSE_MODEL_NAME", "RERANKER_MODEL_NAME", "LLM_MODEL_NAME",
                "ENABLE_RERANKER", "CHILD_CHUNK_SIZE", "CHILD_CHUNK_OVERLAP", "UPSERT_BATCH_SIZE",
                "RRF_PREFETCH_LIMIT", "RRF_TOP_K", "PAGE_BOOST_MULTIPLIER", "FINAL_PARENT_TOP_N",
                "MIN_DIAGNOSTIC_TURNS", "RETRIEVAL_CONFIDENCE_THRESHOLD", "QDRANT_COLLECTION")
        write_json(out/"settings.json", {key:getattr(settings,key) for key in keys})
        packages = sorted({d.name+"=="+d.version for d in importlib.metadata.distributions() if d.name})
        (out/"requirements_frozen.txt").write_text("\n".join(packages)+"\n", encoding="utf-8")
        write_json(out/"manifest.json", dict(version=version, git_commit=commit, git_tag="baseline-"+version,
                   created_at=datetime.now(timezone.utc).isoformat(), python=platform.python_version(),
                   system=platform.system(), architecture=platform.machine(), qdrant=server,
                   points=info["points_count"], server_snapshot=snap["name"],
                   prompts="Tracked in backend/app/graph/nodes.py at git_commit"))
        write_json(out/"checksums.json", {p.relative_to(out).as_posix():digest(p) for p in out.rglob("*") if p.is_file()})
        verify(out)
        out.rename(folder)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "verify"))
    parser.add_argument("version")
    parser.add_argument("--resume-snapshot", help="Exact Qdrant snapshot name from an interrupted run")
    args = parser.parse_args()
    folder = BASE / identifier.validate_python(args.version)
    if args.action == "create":
        capture(args.version, folder, args.resume_snapshot)
    print(verify(folder))

