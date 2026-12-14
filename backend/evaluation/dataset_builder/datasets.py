"""Publish immutable JSONL versions. Verify integrity before loading cases."""
from collections import defaultdict
from hashlib import sha256
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from ..core.schemas import Case, DatasetManifest, SPLITS
from ..core.storage import digest, write_json


def read_cases(path: Path):
    with path.open(encoding="utf-8-sig") as stream:
        for number, line in enumerate(stream, 1):
            try:
                yield Case.model_validate_json(line)
            except ValueError as error:
                raise ValueError(f"Invalid case at {path.name}:{number}") from error


def validate_cases(cases):
    groups = defaultdict(list)
    ids = set()
    for item in cases:
        case = Case.model_validate(item)
        if case.case_id in ids:
            raise ValueError(f"Duplicate case ID: {case.case_id}")
        ids.add(case.case_id)
        groups[case.group_id].append(case)
    if not ids:
        raise ValueError("Empty dataset")
    return groups


def split_for(group, seed, weights):
    key = sha256(f"{seed}:{group}".encode()).digest()
    bucket = int.from_bytes(key[:8], "big") % 100
    for split in SPLITS:
        bucket -= weights[split]
        if bucket < 0:
            return split
    raise ValueError("Invalid split weights")


def publish(workspace, stage, version, cases):
    target = workspace.dataset(stage, version)
    if target.exists():
        raise FileExistsError(target)
    groups = validate_cases(cases)
    config = workspace.config
    partitions = {s: [] for s in SPLITS}
    for group in sorted(groups):
        split = split_for(group, config.seed, config.split_weights)
        partitions[split].extend(groups[group])
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as staging:
        folder = Path(staging) / "dataset"
        folder.mkdir()
        checksums = {}
        for split, rows in partitions.items():
            path = folder / f"{split}.jsonl"
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                for row in sorted(rows, key=lambda c: c.case_id):
                    stream.write(row.model_dump_json(exclude_none=True) + "\n")
            checksums[split] = digest(path)
        manifest = DatasetManifest(
            stage=stage, version=version, created_at=datetime.now(timezone.utc),
            seed=config.seed, split_weights=config.split_weights,
            counts={s: len(rows) for s, rows in partitions.items()}, sha256=checksums,
            reviewed_count=sum(c.human_verified for rows in partitions.values() for c in rows),
        )
        write_json(folder / "manifest.json", manifest.model_dump(mode="json"))
        folder.rename(target)
    return manifest


def load(workspace, stage, version, split):
    if split not in SPLITS:
        raise ValueError("Unknown split")
    folder = workspace.dataset(stage, version)
    manifest = DatasetManifest.model_validate_json((folder / "manifest.json").read_bytes())
    if manifest.stage != stage or manifest.version != version:
        raise ValueError("Mismatched dataset identity")
    path = folder / f"{split}.jsonl"
    if digest(path) != manifest.sha256[split]:
        raise ValueError("Dataset checksum mismatch")
    rows = list(read_cases(path))
    if len(rows) != manifest.counts[split]:
        raise ValueError("Dataset count mismatch")
    if rows:
        for group in validate_cases(rows):
            if split_for(group, manifest.seed, manifest.split_weights) != split:
                raise ValueError("Case in wrong split")
    return manifest, rows
