"""Rehearse portable restore in isolation. Never opens the live collection."""
import argparse
import gzip
import hashlib
import json
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from qdrant_client import QdrantClient, models


def rehearse(base):
    checksums = json.loads((base / "checksums.json").read_text())
    files = ["knowledge/points.jsonl.gz", "knowledge/sqlite/ingestion_state.db",
             "knowledge/sqlite/parent_chunks.db", "collection.json"]
    for name in files:
        with (base / name).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != checksums[name]:
                raise ValueError("Invalid snapshot " + name)
    with tempfile.TemporaryDirectory() as tmp, closing(QdrantClient(":memory:")) as client:
        for name in files[1:3]:
            shutil.copyfile(base / name, Path(tmp) / Path(name).name)
        with closing(sqlite3.connect(Path(tmp) / "ingestion_state.db")) as db:
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("Corrupt state")
            points = {pid: rid for rid, ids in db.execute("SELECT record_id, point_ids_json FROM ingestion_state")
                      for pid in json.loads(ids)}
        with closing(sqlite3.connect(Path(tmp) / "parent_chunks.db")) as db:
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("Corrupt parents")
            parents = dict(db.execute("SELECT parent_id, record_id FROM parent_chunks"))
        params = json.loads((base / "collection.json").read_text())["params"]
        client.create_collection("restore", vectors_config={"dense": models.VectorParams(**params["vectors"]["dense"])},
                                 sparse_vectors_config={"sparse": models.SparseVectorParams(modifier=models.Modifier.IDF)})
        batch = []
        with gzip.open(base / files[0], "rt", encoding="utf8") as f:
            for line in f:
                batch.append(models.PointStruct(**json.loads(line)))
                if len(batch) == 200:
                    client.upsert("restore", batch)
                    batch.clear()
        if batch:
            client.upsert("restore", batch)
        seen, offset = set(), None
        while True:
            rows, offset = client.scroll("restore", offset=offset, limit=200, with_vectors=True)
            for row in rows:
                if (points.get(row.id) != row.payload["record_id"]
                        or parents.get(row.payload["parent_id"]) != row.payload["record_id"]
                        or set(row.vector) != {"dense", "sparse"}):
                    raise ValueError("Restored vector does not match SQLite")
                seen.add(row.id)
            if offset is None:
                break
        if seen != set(points):
            raise ValueError("Snapshot coverage mismatch")
        return dict(points=len(seen), parents=len(parents), cache="start with an empty cache")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path)
    print(json.dumps(rehearse(parser.parse_args().baseline)))
