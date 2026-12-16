"""Shared input path and text normalization for the saved FAQ benchmarks."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "data" / "golden_eval" / "au_qa_5000.jsonl"


def normalized(value: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", value.casefold()).split())
