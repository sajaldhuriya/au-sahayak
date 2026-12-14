"""Build source-extractive evaluation questions from the fast AU scraper corpus."""
import argparse
import hashlib
import json
import random
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "data" / "raw" / "au_bank_rag_clean.json"
OUTPUT = ROOT / "data" / "golden_eval" / "au_qa_5000.jsonl"
HEADING = re.compile(r"^#{1,6}\s+")
SKIP = re.compile(
    r"^(?:apply now|read more|show more|see more|learn more|quick links|related links|more from|"
    r"why au|bank anywhere|top searches|what people search|download|benefits\s*:?$|"
    r"need help\??|no results|frequently asked questions|terms & conditions\s*$|"
    r"was this helpful|is this helpful|did you find this|tell us what you think|share your feedback|"
    r"raise a complaint\s*$|try now|downloads?\s*$|customer support\s*$|contact us\s*$)", re.I,
)
BOILERPLATE_ANSWER = re.compile(
    r"please do not include any personal details in your comment|try now banking services|"
    r"yes no,? i need more help|open in a new window|all rights reserved", re.I,
)


def normalized(value: str) -> str:
    return " ".join(re.sub(r"[^\w]+", " ", value.casefold()).split())


def clean(value: str) -> str:
    value = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", value)
    return " ".join(value.strip(" #*|").replace("**", "").replace("\\*", "").split())


def label(record: dict) -> str:
    title = re.split(r"\s*\|\s*|\s+-\s+AU Small Finance Bank\b|\s*�\s*",
                     record.get("title", ""), maxsplit=1, flags=re.I)[0]
    return clean(title or record.get("sub_topic", ""))[:125]


def is_public_au(record: dict) -> bool:
    url = urlsplit(record.get("url", ""))
    return url.scheme == "https" and url.hostname in {"www.au.bank.in", "www.aubank.in", "au.bank.in", "aubank.in"}


def evidence(lines: list[str]) -> str:
    paragraphs = []
    for line in lines:
        line = clean(line)
        if line and not SKIP.match(line) and not re.fullmatch(r"[-= ]+", line):
            paragraphs.append(line)
    text = " ".join(paragraphs)
    if len(text) <= 500:
        return text
    boundary = max(text.rfind(". ", 150, 497), text.rfind("? ", 150, 497))
    return text[:boundary + 1] if boundary >= 150 else ""


def extract(record: dict):
    title = label(record)
    source = record["url"]
    if not title or SKIP.match(title):
        return
    # The site's default fee table is rendered under a generic account selector.
    # Product-scoped PDF rows are generated separately by ingestion.
    if urlsplit(source).path.rstrip("/") == "/service-fee":
        return
    rows = record["content_markdown"].splitlines()
    for i, raw in enumerate(rows):
        line = clean(raw)
        next_line = rows[i + 1].strip() if i + 1 < len(rows) else ""
        is_heading = bool(HEADING.match(raw) or re.fullmatch(r"[-=]{3,}", next_line))
        is_question = line.endswith("?") and 14 <= len(line) <= 155 and not raw.lstrip().startswith("|")
        if not (is_heading or is_question) or not 5 <= len(line) <= 150 or SKIP.match(line):
            continue
        following = []
        for later in rows[i + 1:i + 12]:
            if HEADING.match(later) or (clean(later).endswith("?") and len(clean(later)) >= 14):
                break
            if not later.strip() and following:
                break
            if later.strip() and not later.lstrip().startswith("|"):
                following.append(later)
        answer = evidence(following)
        if (len(answer) < 45 or len(normalized(answer).split()) < 8 or normalized(answer) == normalized(line)
                or answer.endswith(":") or BOILERPLATE_ANSWER.search(answer)):
            continue
        if is_question:
            end = re.sub(r"\?$", "", line)
            linked = line if normalized(title) in normalized(line) else f"{end} (on AU’s {title} page)?"
            yield linked, f"On AU’s {title} page, {line[:1].lower() + line[1:]}", answer, "faq"
        elif normalized(title) != normalized(line):
            yield (f"What does AU explain about {line} on its {title} page?",
                   f"Where does AU describe {line} for {title}, and what does it say?",
                   answer, "section")

    # Source records may themselves represent one headed subsection.
    section = clean(record.get("sub_topic", ""))
    if 6 <= len(section) <= 105 and not SKIP.match(section) and normalized(section) != normalized(title):
        body = [row for row in rows if row.strip() and not HEADING.match(row)
                and not row.lstrip().startswith("|") and normalized(row) not in {normalized(section), normalized(title)}]
        answer = evidence(body[:3])
        if len(answer) >= 45 and not answer.endswith(":") and not BOILERPLATE_ANSWER.search(answer):
            yield (f"What does AU say about {section} for {title}?",
                   f"Can you explain {section} as described on AU’s {title} page?",
                   answer, "section")


def build(records: list[dict], target: int) -> list[dict]:
    unique_evidence = set()
    candidates = []
    snippets = Counter()
    for record in records:
        if record.get("language", "en") != "en" or not record.get("content_markdown") or not is_public_au(record):
            continue
        source = record["url"]
        content = normalized(record["content_markdown"])
        for question, variant, answer, kind in extract(record):
            key = normalized(answer)
            if key in unique_evidence or normalized(answer) not in content or snippets[source] >= 12:
                continue
            unique_evidence.add(key)
            snippets[source] += 1
            candidates.append((record, question, variant, answer, kind))
    random.Random(18).shuffle(candidates)
    dataset = []
    questions = set()
    for version in (0, 1, 2):
        for record, question, variant, answer, kind in candidates:
            if version == 1:
                question = variant
            elif version == 2:
                question = f"Using AU’s {label(record)} information, how would you answer: {question}"
            question_key = normalized(question)
            if question_key in questions:
                continue
            questions.add(question_key)
            identifier = hashlib.sha256(question_key.encode()).hexdigest()[:16]
            dataset.append({
                "id": identifier,
                "question": question,
                "answer": answer,
                "source_url": record["url"],
                "source_record_id": record["record_id"],
                "source_title": record.get("title", ""),
                "category": record.get("category", "general"),
                "scraped_at": record.get("last_scraped_at"),
                "question_type": kind,
                "paraphrase": bool(version),
            })
            if len(dataset) == target:
                return dataset
    raise ValueError(f"Only {len(dataset)} supported distinct questions generated from {len(candidates)} passages")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--count", type=int, default=5000)
    args = parser.parse_args()
    records = json.loads(args.corpus.read_text(encoding="utf-8"))
    dataset = build(records, args.count)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="\n") as handle:
        for row in dataset:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps({
        "questions": len(dataset), "source_urls": len({r["source_url"] for r in dataset}),
        "unique_evidence_passages": len({(r["source_url"], r["answer"]) for r in dataset}),
        "question_types": dict(Counter(r["question_type"] for r in dataset)),
        "paraphrased_questions": sum(r["paraphrase"] for r in dataset),
    }))


if __name__ == "__main__":
    main()
