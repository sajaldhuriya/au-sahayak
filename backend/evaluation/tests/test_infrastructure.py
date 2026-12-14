import json
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

from evaluation.core.run_manager import Run
from evaluation.core.schemas import Case, SPLITS
from evaluation.core.storage import Workspace
from evaluation.dataset_builder.datasets import load, publish, read_cases, validate_cases


class InfrastructureTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(Path(tmp.name))
        self.stage = "08_retrieval_reranking"
        self.rows = [Case(case_id=f"q{i}", group_id=f"g{i // 2}", question="परीक्षण",
                          inputs={"history": []}, expected={"intent": "sample"}) for i in range(100)]

    def test_init_is_additive(self):
        self.ws.initialize()
        marker = self.ws.stage(self.stage) / "runs" / "old.txt"
        marker.write_text("keep")
        self.ws.initialize()
        self.assertEqual(marker.read_text(), "keep")
        for stage in self.ws.config.stages:
            self.assertTrue((self.ws.stage(stage) / "datasets").is_dir())

    def test_invalid_input(self):
        with self.assertRaises(ValueError):
            validate_cases([])
        with self.assertRaises(ValueError):
            validate_cases(self.rows * 2)
        with self.assertRaises(ValueError):
            Case(case_id="bad", group_id="g", answerable=True, human_verified=True,
                 inputs={"test": True}, expected={"test": True})
        bad = self.ws.root / "bad.jsonl"
        bad.write_text("{}")
        with self.assertRaisesRegex(ValueError, "bad.jsonl:1"):
            list(read_cases(bad))

    def test_identifiers(self):
        for stage, version in [("../raw", "v1"), (self.stage, "../v1")]:
            with self.assertRaises(ValueError):
                self.ws.dataset(stage, version)

    def test_version_and_hash(self):
        publish(self.ws, self.stage, "v1", self.rows)
        with self.assertRaises(FileExistsError):
            publish(self.ws, self.stage, "v1", self.rows)
        (self.ws.dataset(self.stage, "v1") / "test.jsonl").write_text("changed")
        with self.assertRaisesRegex(ValueError, "checksum"):
            load(self.ws, self.stage, "v1", "test")

    def test_reproducible_groups(self):
        a = publish(self.ws, self.stage, "v1", self.rows)
        b = publish(self.ws, self.stage, "v2", reversed(self.rows))
        self.assertEqual(a.sha256, b.sha256)
        seen = set()
        for split in SPLITS:
            _, rows = load(self.ws, self.stage, "v1", split)
            groups = {r.group_id for r in rows}
            self.assertFalse(groups & seen)
            seen.update(groups)
            self.assertEqual(rows[0].question, "परीक्षण")
        self.assertEqual(len(seen), 50)

    def test_run_artifacts(self):
        publish(self.ws, self.stage, "v1", self.rows)
        with Run(self.ws, self.stage, "v1", "development") as run:
            for i, row in enumerate(run.cases):
                run.trace(dict(case_id=row.case_id, trace_id="sample", stage="stub",
                               outcome="ok", elapsed_ms=0.5))
                run.record(dict(case_id=row.case_id, status="pass" if i else "fail"))
            with self.assertRaises(ValueError):
                run.record(dict(case_id=row.case_id, status="pass"))
            run.metrics["examples"] = len(run.cases)
        self.assertEqual(len((run.path / "failures.jsonl").read_text().splitlines()), 1)
        self.assertEqual(json.loads((run.path / "summary.json").read_text())["status"], "completed")
        self.assertEqual(json.loads((run.path / "metrics.json").read_text())["examples"], len(run.cases))

    def test_interrupted_runs(self):
        publish(self.ws, self.stage, "v1", self.rows)
        with Run(self.ws, self.stage, "v1", "development") as partial:
            pass
        with self.assertRaises(RuntimeError):
            with Run(self.ws, self.stage, "v1", "development") as failed:
                raise RuntimeError("synthetic")
        self.assertNotEqual(partial.id, failed.id)
        for run, status in [(partial, "incomplete"), (failed, "failed")]:
            self.assertEqual(json.loads((run.path / "summary.json").read_text())["status"], status)
