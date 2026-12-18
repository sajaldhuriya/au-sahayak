# AU Sahayak V2 evaluation | 18 December 2026

Use the repository root in PowerShell. Each output path must be new. Keep full traces local because they include synthetic questions, published passages and model prompts.

```powershell
$env:HF_HUB_OFFLINE = '1'
$py = 'backend/.venv/Scripts/python.exe'
& $py -B backend/evaluation/inventory.py "$env:TEMP/au-inventory.json"
& $py -B backend/evaluation/v2_replay.py "$env:TEMP/au-rows.jsonl"
& $py -B backend/evaluation/v2_summary.py "$env:TEMP/au-rows.jsonl" "$env:TEMP/au-results.md"
& $py -B backend/evaluation/v2_http.py "$env:TEMP/au-http"
admin_scraper/.venv/Scripts/python.exe -B -m unittest admin_scraper.test_trace
Push-Location backend
.venv/Scripts/python.exe -B -m pytest -q -p no:cacheprovider tests
Pop-Location
```

## Boundaries

- The replay uses the CPU cache and read queries to local Qdrant on 6337. Point tuples give point ID, parent ID, child ordinal, lane or fusion score, then cross-encoder score. Offsets are half-open character ranges within numbered source text. A parent can supply the required fact even if a different child was ranked first.
- The graph uses saved primary rewrites and subqueries. Stored claims are reassigned to a matching quotation when slots move. The old reviewer verdict applies only as a simulation. Actual generative correctness, provider pricing, live web availability and staging remain unmeasured. Replaying a recorded draft after repair cannot demonstrate successful regeneration.
- DUAL_SEARCH defaults to false. Exact schedule pairing is separate. The resolver treats a competing schedule as evidence for comparison. The graph requires a verified resolution of detected competing percentage claims or withholds. Label matching cannot cover every abbreviation, amount-only disagreement or multipart product. Do not infer that every fee conflict is detected.
- The HTTP CLI uses FastAPI TestClient, the session store, CSRF and real workflow routing. Text generation, transport faults, retrieval, cache, telemetry and web content are fixtures. It records synthetic turns and the actual reply text returned by HTTP. A scripted timeout exercises the fallback binding. This is a schema and control-flow check only.
- Use AU_EXTRACTION_TRACE for a private JSONL file and AU_BLOG_REVIEWS for a JSON object keyed by canonical AU URLs. Each review requires topic (education or safety), reviewer, reviewed and expires (ISO dates, expiry exclusive), and sha256 of rendered HTML. No blogs are enabled by default. Only pilot in a separate directory. Expiring the manifest stops new extraction. Previously indexed material would need a separate removal process.
- Canonical PDF metadata is recorded under pages[0].canonical on new extraction. Compare edition, binary hash, effective dates and normalized page hashes separately. A byte difference alone does not establish a policy change.

## Held-out expansion

Keep v2_cases.json immutable. Pass --cases with a separate UTF-8 JSON array of 60–100+ independently authored cases, stratified by language, product, missing evidence, competing dates, threshold equality, safety and channel. Keep translations, siblings and paraphrases in one split. Freeze before tuning. No user logs, identifiers or secrets.

Each case needs a unique id, question, language (en, hi, hinglish), url, rewrite, subqueries (string array), targets (array of parent-prefix:child-ordinal strings), pattern (reviewed regex on selected passage), found and eligible booleans, draft (array of text, source_number and quote objects), review (recorded verdict, supported_ids and resolutions, or null) and judge (historical boolean). Add independent baseline_search, baseline_prompt and baseline_gap booleans. Use empty arrays for unavailable drafts and label them unmeasured. Keep expected evidence and judgments outside the app. For a new benchmark grade actual model outputs independently before interpreting acceptance. For conversational tests group ordered turns under a separate scenario ID in the HTTP driver and provide fresh scripted responses for each turn.
