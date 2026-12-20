"""Transfer only a verified V3 knowledge snapshot, paired SQLite files and speech weights."""
from pathlib import Path
from contextlib import closing
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile

import httpx
from verify_snapshot import COLLECTION, fingerprint, info, restore_empty

ROOT = Path(__file__).resolve().parents[1]
INDEX = Path("indexes/v2_cpu")
DBS = ("parent_chunks.db", "ingestion_state.db")
RAW = ("au_bank_rag_clean.json", "au_sitemap_complete.json")
VOICE = [Path("voice_models/kalam") / n for n in
         ("model.bin", "config.json", "preprocessor_config.json", "tokenizer.json", "vocabulary.json")]
VOICE += [Path("voice_models") / (name + ext)
          for name in ("en_IN-spicor-medium", "hi_IN-rohan-medium", "hi_IN-pratham-medium")
          for ext in (".onnx", ".onnx.json")]
FILES = [INDEX / n for n in DBS] + [INDEX / "raw" / n for n in RAW] + VOICE
SNAP = Path("vectors.snapshot")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_files(folder, manifest_hash):
    manifest = folder / "manifest.json"
    if sha(manifest) != manifest_hash:
        raise ValueError("Manifest hash mismatch")
    data = json.loads(manifest.read_text(encoding="utf8"))
    if data["collection"] != COLLECTION or not data["verified"] or data["dense_dimension"] != 768:
        raise ValueError("Expected a verified V3 source")
    for item in FILES + [SNAP]:
        path = folder / item
        if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
            raise ValueError("Unexpected link")
        if sha(path) != data["files"][item.as_posix()]:
            raise ValueError(f"Damaged transfer file: {item}")
    return data


def package(report, folder):
    data = json.loads(report.read_text(encoding="utf8"))
    snapshot = report.with_name(report.name.removesuffix(".verified.json") + ".snapshot")
    if snapshot.name != data["snapshot"] or sha(snapshot) != data["snapshot_sha256"]:
        raise ValueError("Expected the matching verified snapshot")
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    shutil.copyfile(snapshot, folder / SNAP)
    for item in FILES:
        source, target = ROOT / "data" / item, folder / item
        target.parent.mkdir(parents=True, exist_ok=True)
        if item.suffix == ".db":
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(target)) as dst:
                src.backup(dst)
                if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("Unhealthy SQLite backup")
        else:
            shutil.copyfile(source, target)
    data["files"] = {item.as_posix(): sha(folder / item) for item in FILES + [SNAP]}
    manifest = folder / "manifest.json"
    manifest.write_text(json.dumps(data, indent=2), encoding="utf8")
    digest = sha(manifest)
    verify_files(folder, digest)
    print("Private transfer folder", folder, "Manifest SHA256", digest)


def restore(folder, digest):
    if (os.environ.get("AU_CONTAINER") != "1" or os.environ.get("QDRANT_COLLECTION") != COLLECTION
            or os.environ.get("QDRANT_URL") != "http://qdrant:6333"):
        raise ValueError("Expected the isolated V3 Compose service")
    data = verify_files(folder, digest)
    target = Path("/app/data") / INDEX
    target.mkdir(parents=True, exist_ok=True)
    (target / "raw").mkdir(exist_ok=True)
    if any(p.is_file() for p in target.rglob("*")):
        raise ValueError("Use a fresh V3 volume. Existing files will not be replaced.")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp)
        shutil.copytree(folder / INDEX, staged / "index")
        with closing(sqlite3.connect(staged / "index" / DBS[0])) as db:
            parents = dict(db.execute("SELECT parent_id,record_id FROM parent_chunks WHERE length(trim(full_text))>0"))
        with closing(sqlite3.connect(staged / "index" / DBS[1])) as db:
            points = {pid: rid for rid, ids in db.execute("SELECT record_id,point_ids_json FROM ingestion_state")
                      for pid in json.loads(ids)}
        if len(points) != data["points"] or not parents:
            raise ValueError("Inconsistent knowledge set")
        def check(point):
            payload = point["payload"]
            rid = payload["record_id"]
            if points.get(str(point["id"])) != rid or parents.get(payload["parent_id"]) != rid:
                raise ValueError("Point does not match SQLite records")
        with httpx.Client(base_url="http://qdrant:6333", headers={"api-key": os.environ["QDRANT_API_KEY"]},
                          timeout=300, trust_env=False) as client:
            if client.get("/").raise_for_status().json()["version"] != data["qdrant_version"]:
                raise ValueError("Use the same Qdrant version as the verified source")
            restore_empty(client, folder / SNAP, data["snapshot_sha256"])
            if info(client)[0] != len(points) or fingerprint(client, len(points), 768, check) != data["records_sha256"]:
                raise ValueError("Restored vector verification failed")
        for item in FILES:
            if INDEX in item.parents:
                with (staged / "index" / item.relative_to(INDEX)).open("rb") as src, (target / item.relative_to(INDEX)).open("xb") as dst:
                    shutil.copyfileobj(src, dst)
    print("Verified V3 points and parent links", len(points))


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "package":
        package(Path(sys.argv[2]), Path(sys.argv[3]))
    elif len(sys.argv) == 3 and sys.argv[1] == "restore":
        restore(Path("/transfer"), sys.argv[2])
    else:
        raise SystemExit("Use package REPORT.verified.json NEW_FOLDER or restore MANIFEST_SHA256")
