"""Deterministic scores shared by evaluation commands. None means unmeasured."""
import html
import math
import re
import unicodedata


def normalize(text):
    text = unicodedata.normalize("NFC", html.unescape(text)).casefold()
    return " ".join(text.replace("\u200b", "").replace("\u00ad", "").split())


def anchors(text):
    """Keep qualifiers, currency symbols, digits and punctuation intact."""
    parts = list(dict.fromkeys(normalize(s) for s in text.split("||")))
    if not all(parts):
        raise ValueError("Empty evidence anchor. Use one literal passage or separate passages with ||")
    return parts


def contains(text, anchor):
    # Avoid matching a numeric anchor inside a larger number.
    return re.search(r"(?<!\w)" + re.escape(anchor) + r"(?!\w)", text) is not None


def rate(values):
    valid = [v for v in values if v is not None]
    hits = sum(valid)
    return {"hits": hits, "total": len(valid), "rate": hits / len(valid) if valid else None}


def percentile(values, p):
    if not 0 < p <= 100:
        raise ValueError("Expected percentile in (0, 100]")
    return sorted(values)[math.ceil(p * len(values) / 100) - 1] if values else None


def vector_errors(vectors, dimension):
    """Check Qdrant named vectors without computing new embeddings."""
    errors = []
    dense = vectors.get("dense")
    sparse = vectors.get("sparse")
    finite = lambda x: type(x) in (float, int) and math.isfinite(x)
    if not isinstance(dense, list) or len(dense) != dimension:
        errors.append("dense_dimension")
    elif not all(map(finite, dense)) or not any(dense):
        errors.append("invalid_dense")
    if not isinstance(sparse, dict):
        return errors + ["missing_sparse"]
    keys, weights = sparse.get("indices"), sparse.get("values")
    if not (isinstance(keys, list) and isinstance(weights, list) and keys and len(keys) == len(weights)
            and all(type(k) is int and 0 <= k < 2**32 for k in keys) and len(set(keys)) == len(keys)
            and all(map(finite, weights)) and any(weights)):
        errors.append("invalid_sparse")
    return errors


def passage_distance(reference, candidate):
    """Levenshtein alignment with free text before and after the target passage."""
    if contains(candidate, reference):
        return 0, reference
    # Do not align only a prefix of a larger amount or skip a minus sign.
    forbidden = set()
    for match in re.finditer(r"(?:₹|inr|rs\.?)?\s*[-+]?\d+(?:[.,/-]\d+)*(?:\s*%)?", candidate):
        start = match.start() + len(match[0]) - len(match[0].lstrip())
        forbidden.update(range(start+1, match.end()))
    penalty = len(candidate) + len(reference) + 1
    previous = [(penalty if j in forbidden else 0, j) for j in range(len(candidate) + 1)]
    for i, char in enumerate(reference, 1):
        current = [(i, 0)]
        for j, actual in enumerate(candidate, 1):
            cost, start = previous[j-1]
            current.append(min((cost + (char != actual), start),
                               (previous[j][0] + 1, previous[j][1]),
                               (current[-1][0] + 1, current[-1][1])))
        previous = current
    distance, start, end = min((d, start, j) for j, (d, start) in enumerate(previous) if j not in forbidden)
    return distance, candidate[start:end]


def reference_quality(reference, texts):
    """Compare independent transcripts only. Lower normalized edit distance is better."""
    reference = normalize(reference)
    if not reference or not texts:
        return None, None
    aligned = min(passage_distance(reference, normalize(text)) for text in texts)
    distance, actual = aligned
    numbers = lambda s: re.findall(r"(?:₹|inr|rs\.?)?\s*[-+]?\d+(?:[.,/-]\d+)*(?:\s*%)?", s)
    expected = [n.strip() for n in numbers(reference)]
    numeric = expected == [n.strip() for n in numbers(actual)] if expected else None
    return distance / max(len(reference), len(actual)), numeric


def crosses_boundary(anchor, parent, bodies):
    """Require the entire parent span to be covered by consecutive child bodies."""
    pos = parent.find(anchor)
    while pos >= 0:
        end = pos + len(anchor)
        frontier = pos
        for text in bodies:
            start = parent.find(text, max(0, frontier - len(text)))
            if start < 0 or start > frontier + 1 or parent[frontier:start].strip():
                continue
            frontier = max(frontier, start + len(text))
            if frontier >= end:
                return True
        pos = parent.find(anchor, pos + 1)
    return False


def scores(rows):
    """Eight evidence metrics. Four collection-wide checks are calculated separately."""
    sources = {r["url"]: r["source"] for r in rows}
    distances = [r["ned"] for r in rows if r["ned"] is not None]
    return {
        "source_coverage": rate(sources.values()),
        "anchor_recall": rate(r["extracted"] for r in rows),
        "normalized_edit_distance": {"total": len(distances),
                                     "rate": sum(distances)/len(distances) if distances else None},
        "numerical_accuracy": rate(r["numeric"] for r in rows),
        "evidence_retention": rate(r["cleaned"] for r in rows if r["extracted"]),
        "child_anchor_coverage": rate(r["child"] for r in rows if r["parent"]),
        "boundary_loss": rate(r["boundary"] for r in rows),
        "end_to_end_coverage": rate(r["end_to_end"] for r in rows),
    }


def nearby_terms(text, anchor):
    """Review hint for layout changes. Never awards an exact-match point."""
    from collections import Counter
    tokens = lambda s: re.findall(r"\w+|[^\w\s]", s)
    wanted = tokens(anchor)
    words = tokens(text)
    budget = len(wanted) + 3
    needed = Counter(wanted)
    for i, word in enumerate(words):
        if word in needed and needed <= Counter(words[i:i + budget]):
            return True
    return False



def check_trace_response(response):
    """Langfuse may acknowledge OTLP with JSON, protobuf or no body."""
    import json
    from google.protobuf.message import DecodeError
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse

    response.raise_for_status()
    body = response.content
    if not body or body.strip().lower() in (b"ok", b"success", b'"ok"', b'"success"'):
        return
    if body.lstrip().startswith(b"{"):
        data = json.loads(body)
        if data.get("error") or data.get("errors") or data.get("success") is False or data.get("status") in ("error", "failed"):
            raise ValueError("Langfuse reported a trace ingestion error")
        partial = data.get("partialSuccess", data.get("partial_success")) or {}
        if not isinstance(partial, dict):
            raise ValueError("Unexpected Langfuse partial success response")
        rejected = int(partial.get("rejectedSpans", partial.get("rejected_spans", 0)))
    else:
        try:
            rejected = ExportTraceServiceResponse.FromString(body).partial_success.rejected_spans
        except DecodeError as exc:
            raise ValueError("Unknown Langfuse acknowledgement. Check stored traces before resuming.") from exc
    if rejected:
        raise ValueError(f"Langfuse rejected {rejected} spans")


def upload_key(name, fingerprint, items):
    """A repeated audit's new wall clock time does not create a new experiment."""
    import hashlib
    import json
    ordered = sorted(items, key=lambda pair: pair[0]["id"])
    if not ordered or len({i["id"] for i, _ in ordered}) != len(ordered):
        raise ValueError("Expected unique experiment item IDs")
    payload = json.dumps([name, fingerprint, ordered], sort_keys=True, allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def upload_once(client, name, run_id, fingerprint, items, folder):
    import json
    from filelock import FileLock

    key = upload_key(name, fingerprint, items)
    folder.mkdir(parents=True, exist_ok=True)
    receipt = folder / (key + ".json")
    with FileLock(str(folder / "upload.lock"), timeout=5):
        if receipt.exists():
            state = json.loads(receipt.read_text(encoding="utf8"))
        else:
            state = {"run": run_id, "traces": False, "scores": []}

        def save():
            temp = receipt.with_suffix(".tmp")
            temp.write_text(json.dumps(state), encoding="utf8")
            temp.replace(receipt)

        if state["traces"] and len(state["scores"]) == len(items):
            print("Already uploaded", name, state["run"], len(items), "scores. No requests sent.")
            return
        save()
        send_experiment(client, name, state["run"], fingerprint, items, state=state, save=save)
        print("Langfuse accepted experiment", name, state["run"], len(items), "scores")


def receipt_folder(base, public_key):
    import hashlib
    from pathlib import Path
    destination = hashlib.sha256((base + public_key).encode()).hexdigest()[:20]
    return Path(__file__).resolve().parents[2] / "data/evaluation/results/.uploads" / destination


def track(name, run_id, fingerprint, items):
    """Langfuse native OTLP experiment. No global tracer changes or model calls."""
    import os
    from pathlib import Path
    import httpx
    from dotenv import dotenv_values
    env = dotenv_values(Path(__file__).resolve().parents[2] / ".env", interpolate=False)
    def setting(key):
        return (os.getenv(key) or env.get(key) or "").strip()
    base = setting("LANGFUSE_BASE_URL").rstrip("/")
    auth = (setting("LANGFUSE_PUBLIC_KEY"), setting("LANGFUSE_SECRET_KEY"))
    if not all((base, *auth)):
        raise ValueError("Set LANGFUSE_BASE_URL, LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY in root .env")
    if not re.fullmatch(r"https://(?:us\.|jp\.|hipaa\.)?cloud\.langfuse\.com|http://(?:localhost|127\.0\.0\.1):\d+", base):
        raise ValueError("Use a Langfuse Cloud regional URL or loopback instance")
    with httpx.Client(base_url=base, auth=auth, timeout=30, trust_env=False) as client:
        upload_once(client, name, run_id, fingerprint, items, receipt_folder(base, auth[0]))


def send_experiment(client, name, run_id, fingerprint, items, *, state=None, save=lambda: None):
    import json
    import time
    import uuid
    from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

    if state is None:
        state = {"traces": False, "scores": []}
    batch_key = upload_key(name, fingerprint, items)

    if not re.fullmatch("[a-f0-9]{64}", fingerprint):
        raise ValueError("Expected workbook SHA-256")
    request = ExportTraceServiceRequest()
    resource = request.resource_spans.add()
    for key, val in (("service.name", "au-sahayak-evaluation"), ("langfuse.environment", "experiment")):
        resource.resource.attributes.add(key=key).value.string_value = val
    scope = resource.scope_spans.add()
    scope.scope.name = "au-sahayak-evaluation"
    scores_to_send = []
    for inputs, values in items:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", inputs["id"]):
            raise ValueError("Use short anonymous evaluation IDs")
        seed = batch_key + ":" + inputs["id"]
        trace_id = uuid.uuid5(uuid.NAMESPACE_URL, seed + ":trace").bytes
        span_id = uuid.uuid5(uuid.NAMESPACE_URL, seed + ":span").bytes[:8]
        now = time.time_ns()
        span = scope.spans.add(trace_id=trace_id, span_id=span_id, name=name, kind=1,
                               start_time_unix_nano=now, end_time_unix_nano=now+1)
        attrs = {
            "langfuse.experiment.id": run_id, "langfuse.experiment.name": name + "-" + run_id,
            "langfuse.experiment.metadata.workbook": fingerprint,
            "langfuse.experiment.item.id": inputs["id"],
            "langfuse.experiment.item.root_observation_id": span_id.hex(),
            "langfuse.observation.input": json.dumps(inputs),
            "langfuse.observation.output": json.dumps(values, allow_nan=False),
        }
        for key, value in attrs.items():
            span.attributes.add(key=key).value.string_value = value
        # One score per item. All stage flags remain available in the experiment output.
        metric = (inputs["id"] if name == "au-v2-ingestion-summary" else
                  next(k for k in ("generation_success", "context_final", "indexed", "parent", "turn_pass", "technical_error", "recall_at_10") if k in values))
        cohort = ("approved_" if inputs["approved"] else "diagnostic_") if "approved" in inputs else ""
        scores_to_send.append(dict(id=str(uuid.uuid5(uuid.NAMESPACE_URL, seed + ":score")),
                                   traceId=trace_id.hex(), observationId=span_id.hex(),
                                   name=cohort + metric, value=float(values[metric]), dataType="NUMERIC"))
    if not state["traces"]:
        response = client.post("/api/public/otel/v1/traces", content=request.SerializeToString(),
                               headers={"Content-Type": "application/x-protobuf"})
        check_trace_response(response)
        state["traces"] = True
        save()
    # Reconcile an interrupted write first even if Excel rows were reordered.
    scores_to_send.sort(key=lambda score: score["id"] != state.get("pending"))
    for score in scores_to_send:
        if score["id"] in state["scores"]:
            continue
        # If the previous process died after sending, reconcile before retrying.
        if state.get("pending") == score["id"] and score_exists(client, score):
            state["scores"].append(score["id"])
            state.pop("pending")
            save()
            continue
        state["pending"] = score["id"]
        save()
        response = client.post("/api/public/scores", json=score)
        if 400 <= response.status_code < 500 and response.status_code != 408:
            state.pop("pending")
            save()
        response.raise_for_status()
        state["scores"].append(score["id"])
        state.pop("pending")
        save()


def score_exists(client, score):
    """Resolve an interrupted write. Never guess when the read is unauthorized."""
    params = {"name": score["name"], "limit": 100, "fields": "core,subject"}
    while True:
        page = client.get("/api/public/v3/scores", params=params).raise_for_status().json()
        for row in page["data"]:
            if row["id"] == score["id"]:
                subject = row["subject"]
                if (subject["traceId"], subject["id"], row["value"]) != (
                        score["traceId"], score["observationId"], score["value"]):
                    raise ValueError("Stored Langfuse score conflicts with local result")
                return True
        cursor = page["meta"].get("cursor")
        if not cursor:
            return False
        params["cursor"] = cursor


def rank_scores(ids, targets):
    """Equivalent point IDs count once toward each required evidence anchor."""
    if not targets or not all(targets.values()):
        raise ValueError("Missing evidence targets")
    ranks = {k: next((i for i, pid in enumerate(ids[:10], 1) if pid in options), None)
             for k, options in targets.items()}
    first = min((r for r in ranks.values() if r), default=None)
    def recall(k):
        return sum(r is not None and r <= k for r in ranks.values()) / len(ranks)
    return dict(anchor_ranks=ranks, first_rank=first, hit_at_1=int(first == 1),
                hit_at_5=int(first is not None and first <= 5), recall_at_5=recall(5),
                recall_at_10=recall(10), rr_at_10=1/first if first else 0)


def retrieval_summary(rows):
    """Macro averages on questions with known point targets."""
    def mean(field):
        return round(sum(r[field] for r in rows) / len(rows), 6)
    result = dict(count=len(rows), hit_at_1=mean("hit_at_1"), hit_at_5=mean("hit_at_5"),
                  recall_at_5=mean("recall_at_5"), recall_at_10=mean("recall_at_10"),
                  mrr_at_10=mean("rr_at_10"), precision_at_5=None, ndcg_at_5=None,
                  misses_at_10=sum(not r["first_rank"] for r in rows))
    for field in ("embedding_ms", "search_ms", "latency_ms"):
        result[field] = {f"p{p}": percentile([r[field] for r in rows], p) for p in (50, 95)}
    return result
