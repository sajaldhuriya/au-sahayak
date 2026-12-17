"""Create a native local V2 snapshot and prove it restores into a disposable Qdrant."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.parse import quote

import httpx

COLLECTION = "au_bank_rag_v2"
BASE = "/collections/" + COLLECTION
SOURCE = "http://127.0.0.1:6337"
CONTAINER = "au-sahayak-qdrant-v2"


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def result(response):
    response.raise_for_status()
    body = response.json()
    if body["status"] != "ok":
        raise RuntimeError("Qdrant operation failed")
    return body["result"]


def info(client):
    data = result(client.get(BASE))
    count = result(client.post(BASE + "/points/count", json={"exact": True}))["count"]
    if not count or data["status"] != "green":
        raise RuntimeError("Expected a healthy, nonempty V2 collection")
    return count, data["config"]["params"], data["payload_schema"]


def snapshot(source, directory):
    meta = result(source.post(BASE + "/snapshots", params={"wait": "true"}))
    name = meta["name"]
    if Path(name).name != name or not name.endswith(".snapshot"):
        raise ValueError("Invalid snapshot name")
    target = directory / name
    tmp = target.with_suffix(".partial")
    with source.stream("GET", BASE + "/snapshots/" + quote(name, safe="")) as response:
        response.raise_for_status()
        with tmp.open("xb") as out:
            for block in response.iter_bytes():
                out.write(block)
    with tmp.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if tmp.stat().st_size != meta["size"] or digest != meta["checksum"]:
        raise RuntimeError("Snapshot size or SHA-256 mismatch")
    if target.exists():
        raise FileExistsError(target)
    tmp.rename(target)
    print("Verified download:", target, target.stat().st_size, digest, flush=True)
    return target, digest


def fingerprint(client, count, dim, visit=None):
    offset = None
    digest = hashlib.sha256()
    seen = set()
    while True:
        request = dict(limit=128, with_vector=True, with_payload=True)
        if offset is not None:
            request["offset"] = offset
        batch = result(client.post(BASE + "/points/scroll", json=request))
        for point in batch["points"]:
            key = point["id"]
            vectors = point["vector"]
            sparse = vectors["sparse"]
            if (key in seen or len(vectors["dense"]) != dim or not sparse["indices"]
                    or len(sparse["indices"]) != len(sparse["values"]) or not point["payload"]):
                raise RuntimeError(f"Invalid or duplicate point: {key}")
            seen.add(key)
            if visit is not None:
                visit(point)
            record = [key, vectors, point["payload"]]
            digest.update(json.dumps(record, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode() + b"\n")
        offset = batch["next_page_offset"]
        if offset is None:
            break
    if len(seen) != count:
        raise RuntimeError(f"Expected {count} unique records, got {len(seen)}")
    print("Scanned", len(seen), "points:", digest.hexdigest(), flush=True)
    return digest.hexdigest()


def restore_empty(dest, file, checksum):
    for _ in range(60):
        try:
            if dest.get("/readyz").is_success:
                break
        except httpx.ConnectError:
            pass
        time.sleep(1)
    else:
        raise TimeoutError("Isolated server did not start")
    if result(dest.get("/collections"))["collections"]:
        raise RuntimeError("Refusing to restore into a nonempty server")
    with file.open("rb") as archive:
        result(dest.post(BASE + "/snapshots/upload",
                         params={"priority": "snapshot", "wait": "true", "checksum": checksum},
                         files={"snapshot": (file.name, archive, "application/octet-stream")}))
    for _ in range(120):
        if result(dest.get(BASE))["status"] == "green":
            break
        time.sleep(1)


def verify(source, dest, file, checksum, expected):
    restore_empty(dest, file, checksum)
    count, params, _ = expected
    if info(dest) != expected:
        raise RuntimeError("Restored count, vector settings or payload schema mismatch")
    dim = params["vectors"]["dense"]["size"]
    original = fingerprint(source, count, dim)
    restored = fingerprint(dest, count, dim)
    if original != restored or info(source) != expected:
        raise RuntimeError("Record mismatch or concurrent update. Pause refresh and retry.")
    return {"points": count, "dense_dimension": dim, "records_sha256": original,
            "collection": COLLECTION, "snapshot": file.name, "snapshot_sha256": checksum,
            "bytes": file.stat().st_size, "verified": True}


def main():
    directory = Path(os.environ["LOCALAPPDATA"]) / "AU-Sahayak" / "backups" / "v2"
    directory.mkdir(parents=True, exist_ok=True)
    image = docker("inspect", "--format", "{{.Image}}", CONTAINER)
    with httpx.Client(base_url=SOURCE, timeout=300, trust_env=False) as source:
        version = source.get("/").raise_for_status().json()["version"]
        expected = info(source)
        file, checksum = snapshot(source, directory)
        # Never mount the live database. The container owns its anonymous volume.
        cid = docker("run", "-d", "--rm", "--pull=never", "-p", "127.0.0.1::6333",
                     "-v", "/qdrant/storage", "-e", "QDRANT__TELEMETRY_DISABLED=true", image)
        try:
            addr = docker("port", cid, "6333/tcp")
            if not addr.startswith("127.0.0.1:") or "http://" + addr == SOURCE:
                raise RuntimeError("Invalid temporary endpoint")
            with httpx.Client(base_url="http://" + addr, timeout=300, trust_env=False) as dest:
                report = verify(source, dest, file, checksum, expected)
        finally:
            docker("stop", cid)
        report.update(qdrant_version=version, image=image)
        file.with_suffix(".verified.json").write_text(json.dumps(report, indent=2), encoding="utf8")
        print(json.dumps(report))


if __name__ == "__main__":
    main()
