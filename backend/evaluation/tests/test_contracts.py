import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from evaluation.core.storage import Workspace
from evaluation.dataset_builder.contracts import (MODELS, PLAN, Source, Evidence, parse,
                                                  validate_bundle)
from evaluation.dataset_builder.datasets import load, publish
from evaluation.dataset_builder.preflight import check

URL = "https://www.au.bank.in/synthetic"
HASH = hashlib.sha256(b"fixture").hexdigest()


def example(stage):
    i = list(PLAN).index(stage)
    def values(fields):
        row = {}
        for field in fields:
            name, _, kind = field.replace("[]", ":list").partition(":")
            row[name] = {"history": [], "list": ["fixture"], "url": URL, "url?": URL, "discovery": URL,
                         "action": "clarify", "int": 0, "bool": False,
                         "grades": {"e1": 3}}.get(kind, "fixture")
        return row
    data = dict(case_id=f"test_{i}", group_id="family", stage=stage,
                inputs=values(PLAN[stage]["inputs"]), expected=values(PLAN[stage]["expected"]),
                annotation=dict(scenario_id=f"scenario_{i}",basis="technical", local_status="na",
                                as_of="2026-12-14", rubric="synthetic only", reviewers=["alice"],
                                status="verified", high_risk=False), human_verified=True)
    if i in (5,8,9,11,12,13,14,15,16):
        data.update(question="Synthetic test question?",language="en")
    if i in (2,4,6):
        data.update(source_ids=["s1"],evidence_ids=["e1"])
        data["inputs"]["snapshot_id"] = "s1"
    if i == 5:
        data["inputs"]["candidate_ids"] = ["yes","no"]
        data["expected"].update(positive_ids=["yes"],negative_ids=["no"])
    if i == 10:
        data.update(source_ids=["s1","s2"])
        data["inputs"].update(before_id="s1",after_id="s2")
    return data


class ContractsTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        (self.path/HASH).write_bytes(b"fixture")
        self.s = dict(source_id="s1",family_id="family",url=URL,kind="pdf",title="Test",
                      captured_at="2026-12-14T01:00:00Z",sha256=HASH,language="en",
                      version_note="test only",status="verified")
        self.e = dict(evidence_id="e1",source_id="s1",locator="Section 1",excerpt="fixture",
                      page=1,applicability="fixture",status="verified")
        self.case = example("16_end_to_end")
        self.case.update(source_ids=["s1"],evidence_ids=["e1"],answerable=True,reference_answer="private")
        self.case["annotation"].update(basis="official",local_status="absent",high_risk=True,
                                      reviewers=["alice","bob"],claims=[dict(fact="fixture",evidence_ids=["e1"])])

    def bundle(self, cases=None):
        for name,items in [("sources",[self.s]),("evidence",[self.e]),("cases",cases or [self.case])]:
            (self.path/(name+".jsonl")).write_text("".join(json.dumps(i)+"\n" for i in items),encoding="utf8")
        return check(self.path,self.path,True)

    def test_all_stage_roundtrips(self):
        ws = Workspace(self.path)
        self.assertEqual(len(PLAN),17)
        for stage in PLAN:
            with self.subTest(stage=stage):
                row = parse(json.dumps(example(stage)))
                self.assertEqual(row.model_json_schema()["properties"]["stage"]["const"],stage)
                m = publish(ws,stage,"test", [row.as_case()])
                split = next(k for k,n in m.counts.items() if n)
                _,cases = load(ws,stage,"test",split)
                self.assertEqual(cases[0].expected["annotation"]["scenario_id"],row.annotation.scenario_id)

    def test_separation(self):
        self.assertIn("16_end_to_end", self.bundle())
        self.assertEqual(set(parse(json.dumps(self.case)).public_inputs()),{"question","history","page"})
        self.case["inputs"]["expected"] = "private"
        with self.assertRaises(ValueError):
            self.bundle()

    def test_bad_hash(self):
        (self.path/HASH).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"snapshot"):
            self.bundle()

    def test_missing_page(self):
        del self.e["page"]
        with self.assertRaisesRegex(ValueError,"page"):
            self.bundle()

    def test_official_host(self):
        self.s["url"] = URL.replace(".in/",".in.invalid/")
        with self.assertRaises(ValueError):
            self.bundle()

    def test_stale(self):
        self.s["effective_to"]="2026-01-01"
        with self.assertRaisesRegex(ValueError,"effective"):
            self.bundle()

    def test_review(self):
        self.case["annotation"]["reviewers"]=["alice","Alice"]
        with self.assertRaises(ValueError):
            self.bundle()

    def test_dangling(self):
        self.e["evidence_id"]="e2"
        with self.assertRaisesRegex(ValueError,"Dangling"):
            self.bundle()

    def test_leakage(self):
        second = dict(self.case,case_id="other",group_id="alternative")
        with self.assertRaisesRegex(ValueError,"group"):
            self.bundle([self.case,second])

    def test_table(self):
        self.e["table_row"]="row"
        with self.assertRaises(ValueError):
            self.bundle()

    def test_consent(self):
        row=example("14_ticketing")
        row["expected"].update(ticket_count=1,action="create_ticket")
        with self.assertRaises(ValueError):
            parse(json.dumps(row))
