"""Evaluation artifact writer. No application imports or automatic evaluation."""
from collections import Counter
from datetime import datetime, timezone
from uuid import uuid4

from ..dataset_builder.datasets import load
from .schemas import Result, Trace
from .storage import append, write_json


def utc():
    return datetime.now(timezone.utc)


class Run:
    def __init__(self, workspace, stage, version, split, *, settings=None):
        manifest, self.cases = load(workspace, stage, version, split)
        if not self.cases:
            raise ValueError("Cannot run an empty split")
        self.started = utc()
        self.id = self.started.strftime("%Y%m%dT%H%M%SZ_") + uuid4().hex[:12]
        self.path = workspace.stage(stage) / "runs" / self.id
        self.config = dict(run_id=self.id, started_at=self.started.isoformat(), split=split,
                           dataset=manifest.model_dump(mode="json"), settings=settings or {})
        self.pending = {c.case_id for c in self.cases}
        self.counts = Counter()
        self.metrics = {}
        self.active = False

    def __enter__(self):
        self.path.mkdir(parents=True, exist_ok=False)
        write_json(self.path / "config.json", self.config)
        for name in ("results", "failures", "traces"):
            (self.path / f"{name}.jsonl").touch(exist_ok=False)
        self.active = True
        self._summary("running")
        return self

    def _check(self, case_id):
        if not self.active or case_id not in self.pending:
            raise ValueError("Inactive run, unknown case or already completed case")

    def trace(self, item):
        row = Trace.model_validate(item)
        self._check(row.case_id)
        append(self.path / "traces.jsonl", row)

    def record(self, item):
        row = Result.model_validate(item)
        self._check(row.case_id)
        append(self.path / "results.jsonl", row)
        if row.status in ("fail", "error"):
            append(self.path / "failures.jsonl", row)
        self.pending.remove(row.case_id)
        self.counts[row.status] += 1

    def _summary(self, status, error=None):
        write_json(self.path / "summary.json", dict(
            run_id=self.id, status=status, counts=dict(self.counts), pending=len(self.pending),
            updated_at=utc().isoformat(), error_type=error,
        ))

    def __exit__(self, exc_type, exc, tb):
        self.active = False
        status = "failed" if exc_type else ("incomplete" if self.pending else "completed")
        self._summary(status, exc_type.__name__ if exc_type else None)
        if not exc_type:
            write_json(self.path / "metrics.json", self.metrics)
