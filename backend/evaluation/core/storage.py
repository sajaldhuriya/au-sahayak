import hashlib
import json
from pathlib import Path
from uuid import uuid4

from pydantic import TypeAdapter

from .config import DEFAULT_ROOT, load_config
from .schemas import Name

identifier = TypeAdapter(Name)


class Workspace:
    def __init__(self, root: Path = DEFAULT_ROOT, config=None):
        self.root = root.resolve()
        self.config = config or load_config()

    def stage(self, stage: str) -> Path:
        if stage not in self.config.stages:
            raise ValueError(f"Unknown evaluation stage: {stage}")
        return self.root / stage

    def initialize(self):
        for path in ("baselines", "experiments", "comparisons", "reports",
                     "shared/sources", "shared/evidence", "shared/questions",
                     "shared/annotations", "shared/splits", "shared/snapshots"):
            (self.root / path).mkdir(parents=True, exist_ok=True)
        for stage in self.config.stages:
            for folder in ("datasets", "runs", "comparisons", "reports"):
                (self.stage(stage) / folder).mkdir(parents=True, exist_ok=True)

    def dataset(self, stage, version):
        return self.stage(stage) / "datasets" / identifier.validate_python(version, strict=True)


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_json(path: Path, data):
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                        encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def append(path: Path, row):
    with path.open("a", encoding="utf-8") as f:
        f.write(row.model_dump_json(exclude_none=True) + "\n")
