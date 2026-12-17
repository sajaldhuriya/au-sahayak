# AU Sahayak V2 — Local runner

Open PowerShell at the repository root. Use section 1 for an existing installation.

## First-time setup for V2

Use a fresh working copy on Windows with Python 3.13, Node.js with npm, Docker Desktop and Chrome. Skip these setup commands on an existing installation. Keep credentials out of Git.

```powershell
$root = (Get-Location).Path.Replace('\','/')
if (Test-Path -LiteralPath '.env') { throw 'Existing .env found. Keep it and review settings manually.' }
if (!(Test-Path -LiteralPath '.env.example')) { throw 'Open the repository root.' }
$template = [IO.File]::ReadAllText("$root/.env.example")
[IO.File]::WriteAllText("$root/.env", $template.Replace('__PROJECT_ROOT__', $root), [Text.UTF8Encoding]::new($false))
py -3.13 -m venv backend/.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
py -3.13 -m venv admin_scraper/.venv
.\admin_scraper\.venv\Scripts\python.exe -m pip install -r admin_scraper/requirements.txt
npm.cmd ci --prefix frontend
```

Set your own ADMIN_SECRET_KEY and the chosen provider key in the root .env before using those features. Set DEEPSEEK_API_KEY for the primary model. Set GROQ_API_KEY and LLM_MODEL_NAME for Groq failover. Keep tracing off unless configured deliberately. The backend requirements include Logfire and OpenTelemetry. For Logfire export, configure AU_TRACE_MODE, AU_TRACE_EXPORT=logfire and LOGFIRE_TOKEN locally.

### Prepare an isolated V2 index

The repository does not include source data. Obtain the team's approved [V2 raw snapshot](data/README.md) and place it under data/indexes/v2_cpu/raw/. Check its manifest and hashes. If the snapshot is unavailable, you can still inspect the code and type-check the frontend. Do not run ingestion on empty sources.

For an initial build only, on a machine with no V2 container, volume or index database, pick the team's Qdrant image tag and use these commands. Initial model downloads and CPU embedding can take considerable time. Run with the backend stopped.

```powershell
$index = 'data/indexes/v2_cpu'
foreach ($name in 'au_bank_rag_clean.json','au_sitemap_complete.json','pdf_selection.json','pdf_cache/discovered') {
    if (!(Test-Path -LiteralPath "$index/raw/$name")) { throw "Missing $name" }
}
if (Get-ChildItem -LiteralPath $index -Filter '*.db') { throw 'Existing V2 index. Stop and review.' }
$image = Read-Host 'Team Qdrant image including tag (qdrant/qdrant:vX.Y.Z)'
if ($image -notmatch '^qdrant/qdrant:v[0-9]+\.[0-9]+\.[0-9]+$') { throw 'Use a versioned Qdrant image' }
$volumes = docker.exe volume ls --format '{{.Name}}'
if ($LASTEXITCODE -ne 0 -or $volumes -contains 'au-sahayak-v2') { throw 'Check Docker and existing storage' }
docker.exe run -d --name au-sahayak-qdrant-v2 -p 127.0.0.1:6337:6333 -v au-sahayak-v2:/qdrant/storage $image
if ($LASTEXITCODE -ne 0) { throw 'Container was not created' }
```

After Qdrant is ready, confirm the root .env targets port 6337 and the V2 collection and paths. Check for conflicting shell overrides and backend/.env before continuing.

```powershell
Invoke-RestMethod http://127.0.0.1:6337/collections -ErrorAction Stop
Push-Location backend
try {
    .\.venv\Scripts\python.exe -m app.ingestion.pipeline
    if ($LASTEXITCODE -ne 0) { throw 'Ingestion failed. Inspect the error before starting the app.' }
} finally {
    Pop-Location
}
```

The historical builder `backend/scripts/build_v2_cpu.py` reproduces a specific historical 314-PDF batch and requires its original report files, the checksummed V1 baseline raw files and cached models. Do not use it for routine refreshes.


## 1. Start the local application

This starts an existing installation. You need Docker Desktop running, Node.js and npm, the backend virtual environment, a configured root `.env`, and the existing Qdrant container and index files. Keep secrets in `.env`. For V2, check that `INDEX_VERSION=v2` and the V2 data paths are configured.

```powershell
powershell.exe -NoProfile -File .\scripts\start.ps1
```

The launcher checks Qdrant, starts the existing container if necessary, and starts FastAPI and the frontend if they are offline. It opens the portal in your default browser. It does not rebuild embeddings.

To skip opening the browser, use this alternative

```powershell
.\scripts\start.ps1 -NoBrowser
```

- [Chatbot](http://localhost:5173/)
- [Staff dashboard](http://localhost:5173/admin) — sign in with the value of `ADMIN_SECRET_KEY` from the root `.env`.
- [API documentation](http://127.0.0.1:8001/docs)
- [Backend health](http://127.0.0.1:8001/health)

Check that the API reports `status` as `ok` and the collection as `au_bank_rag_v2`.

```powershell
Invoke-RestMethod 'http://127.0.0.1:8001/health' | Select-Object status, collection, qdrant_available
```

V2 uses local Qdrant port 6337. If startup fails, inspect `run-logs/backend.err.log` and `run-logs/frontend.err.log`. The launcher reuses running services. Backend configuration changes need a backend restart.

## 2. Open the running frontend in Microsoft Edge

```powershell
Start-Process -FilePath 'msedge.exe' -ArgumentList 'http://localhost:5173/'
```

This opens the page only. The removed VS Code launch profile also attached the Edge debugger with `frontend/` as its web root. Use Edge DevTools (F12) for browser debugging.

## 3. Backend checks

The backend test suite is deferred. See the [GitHub Actions checklist](backend/tests/README.md) for planned checks and the location of the previous tests.

## 4. Build the frontend

```powershell
Push-Location .\frontend
try {
    npm.cmd run build
} finally {
    Pop-Location
}
```

This type-checks the frontend and builds production assets in `frontend/dist/`. On a fresh checkout, run `npm.cmd ci` inside `frontend/` first.

## 5. Refresh the current V2 knowledge base

Use **Refresh embeddings** in the [staff dashboard](http://localhost:5173/admin). Check the active collection first. A manual refresh may open Chrome for verification. Leave it open until the job finishes. Follow progress and review any partial results in **Knowledge**.

The dashboard worker and web fallback use the corpus at `RAW_JSON_PATH` and its neighboring `au_sitemap_complete.json`. Restart the backend after changing paths. The standalone scraper defaults to `data/staging/raw/`. Running the standalone scraper alone does not refresh the live V2 index.

## 6. Discover and prepare PDFs separately

Use section 5 for routine V2 refreshes. These maintenance commands update files on disk. Run them separately from a dashboard refresh. See [PDF discovery and verification](PROJECT_GUIDE.md#pdf-discovery-and-verification) for selection rules and limitations.

### Discover links

From the project root, run a standalone sweep to revisit pages with unchanged dates, other languages and pages outside the normal HTML scope. It opens Chrome and writes the catalogue under `data/staging/raw/` by default.

```powershell
.\admin_scraper\.venv\Scripts\python.exe -B -m admin_scraper.fast_au_scraper --pdf-sweep
```

To download up to ten due selected PDFs plus pinned sources in the same browser session, use this variant instead.

```powershell
.\admin_scraper\.venv\Scripts\python.exe -B -m admin_scraper.fast_au_scraper --pdf-sweep --pdf-batch 10
```

Review `pdf_sweep.json` for observed, failed or blocked, and pending pages. Inspect `pdf_candidates.json` for source pages, labels, dates and selection decisions. If staging ran, check `pdf_browser_results.json` for download outcomes.

### Prepare a standalone batch without updating Qdrant

The backend queue reads the directory containing `RAW_JSON_PATH`. The following PowerShell block temporarily points it to the standalone catalogue and restores your previous setting afterward. This prevents a standalone batch from accidentally updating the live V2 selection file.

```powershell
$previousRaw = $env:RAW_JSON_PATH
$standaloneRaw = Join-Path (Get-Location) 'data\staging\raw\au_bank_rag_clean.json'
if (-not (Test-Path -LiteralPath '.\data\staging\raw\pdf_candidates.json')) {
    throw 'Run standalone PDF discovery first.'
}
Push-Location .\backend
try {
    $env:RAW_JSON_PATH = $standaloneRaw
    .\.venv\Scripts\python.exe -B -m app.ingestion.pdf_queue --limit 10
} finally {
    $env:RAW_JSON_PATH = $previousRaw
    Pop-Location
}
```

Review `data/staging/raw/pdf_selection.json` for statuses, errors and page methods. Compare any `.review.json` drafts beside the archived PDFs with the originals. Preparing a batch does not generate embeddings.

### Optional English OCR

Place Tesseract's `tessdata_fast/eng.traineddata` file in `data/tessdata/`, or set `TESSDATA_PREFIX` to the directory containing that file before starting the backend or running the queue. Review OCR output manually before using it as evidence.


## 7. Check the chatbot manually without Python

Place an approved local copy of the private workbook at `data/evaluation/AU_V2.xlsx`. Start a fresh session for each case. Match the page and language and send follow-ups in the same session. Record the response and citations before comparing with the Cases and Evidence tabs. Use synthetic data only and never submit a real ticket. Mark unclear evidence for independent review.

## 8. Phase 2 ingestion evaluation (12 metrics)

Run from the **au-sahayak repository root** in PowerShell. Save AU_V2.xlsx first. Use a stable V2 snapshot and wait for any staff refresh to finish. The audit reads local sources, SQLite and Qdrant. It does not run the chatbot, create embeddings or modify the index. Neither the frontend nor API server is required.

### Check the workbook and local files

```powershell
$python = '.\backend\.venv\Scripts\python.exe'
$runner = '.\backend\evaluation\run.py'
& $python $runner check
& $python $runner ingestion
```

The second command is optional. It skips Qdrant and leaves index-dependent metrics unmeasured.

### Run the full audit

Open Docker Desktop and wait for its engine. Start the existing V2 container only if stopped. If it is missing, check the V2 setup and volume in section 1 before proceeding. Do not create an empty replacement for evaluation.

```powershell
$python = '.\backend\.venv\Scripts\python.exe'
$runner = '.\backend\evaluation\run.py'
$running = docker.exe inspect --format '{{.State.Running}}' au-sahayak-qdrant-v2
if ($LASTEXITCODE -ne 0) { throw 'Check Docker Desktop and the existing V2 container.' }
if ($running -ne 'true') { docker.exe start au-sahayak-qdrant-v2 }
# Wait until the existing collection responds before running the audit.
$uri = 'http://127.0.0.1:6337/collections/au_bank_rag_v2'
$ready = $false
for ($i = 0; $i -lt 30; $i++) {
    try {
        $info = Invoke-RestMethod $uri -TimeoutSec 3 -ErrorAction Stop
        if ($info.result.points_count -gt 0) { $ready = $true; break }
    } catch {}
    Start-Sleep -Seconds 2
}
if (!$ready) { throw 'V2 is unavailable or empty. Check Docker and the collection.' }
& $python $runner ingestion --index
if ($LASTEXITCODE -ne 0) { throw 'Evaluation failed. Check the output above.' }
```

The command prints the new report path. To read the latest local result in PowerShell:

```powershell
$file = Get-ChildItem .\data\evaluation\results\ingestion_*.json | Sort-Object Name -Descending | Select-Object -First 1
$report = Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
$report.collection_metrics
$report.cohorts.diagnostic.overall
$report.cohorts.approved.overall
$report.anchors | Where-Object failure | Format-Table evidence,format,failure
$report.inventory.qdrant.issues | Select-Object -First 10
```

### Supply references and interpret the scores

The workbook stays in `data/evaluation/AU_V2.xlsx`. Use row 4 for headers. See [evaluation instructions](backend/evaluation/README.md) for reviewer assignments. Keep source text in the original language. Enter separate literal anchors using `||`. Do not use paraphrased expected answers as reference transcripts.

For edit distance and numerical accuracy, use a short independently transcribed contiguous passage from an approved Website row's Evidence cell. Alternatively add an optional `Reference text` column on Evidence or Website with an independent transcript. Include units, numbers and surrounding wording. For PDFs specify one page per evidence row, e.g. `Page 2`. The whole conversation and linked evidence must be approved. A missing eligible reference produces an unmeasured result. Website coverage is limited to sampled URLs.

| Metric | Denominator and meaning |
| --- | --- |
| Source coverage | Distinct sampled URLs present in the saved HTML or verified PDF inventory, divided by distinct sampled URLs. |
| Anchor recall | Extracted literal anchors divided by all expected anchors. |
| Normalized edit distance | Mean character edits to the closest local span divided by the longer string length for each aligned transcript. Lower is better. Each transcript counts once. |
| Numerical accuracy | Fraction of aligned numeric transcripts preserving the ordered list of numbers, including recognized currency signs, percentages and numeric dates. Review table associations manually. |
| Evidence retention | Extracted anchors that survive the production pre-chunk cleaner. Earlier HTML scraper cleanup cannot be isolated from this snapshot. |
| Parent coverage | State records with a parent divided by all committed records, including intentionally skipped stubs. |
| Child anchor coverage | Parent-retained anchors that fit within one stored child body. Missing child sets without a hit are excluded and investigated through index completeness. |
| Boundary loss | Fraction of assessable parent anchors split across child bodies with reconstructable coverage and no single-child hit. Lower is better. |
| Vector integrity | Live points with a finite nonzero dense vector of the configured dimension and a valid nonempty sparse vector. |
| Index completeness | Expected point IDs present divided by distinct IDs in ingestion state. Extra points are listed separately. |
| Metadata integrity | Live points passing ID, parent, source URL, category, title, section, text hash and mapping checks. |
| End-to-end evidence coverage | All expected anchors surviving every stage in at least one valid, correctly linked stored point. |

The four collection checks cover the whole V2 index and state. The remaining eight use separate cohorts for diagnostic and approved evidence. Read `by_format` for HTML and PDF results. An empty denominator displays as unmeasured. There is no combined average. These checks cannot establish semantic retrieval accuracy.

### Optional approved-only run and Langfuse export

```powershell
# Only after your reviewers approve cases and evidence
& $python $runner ingestion --index --approved-only
# Run this alternative only when you want to send scores to Langfuse
& $python $runner ingestion --index --approved-only --langfuse
```

Use the Langfuse keys described in [backend/evaluation/README.md](backend/evaluation/README.md). The explicit export sends anchor outcomes and a separate `au-v2-ingestion-summary` experiment for measured scores. Unmeasured scores are omitted. Keep local upload receipts. Omit `--approved-only` for diagnostic checks.

## 9. Optional DeepSeek judge for saved chatbot answers

Use this after an approved synthetic replay. The judge is separate from ingestion and never calls Groq. It uses the root .env DEEPSEEK_API_KEY and deepseek-flash. Each eligible request can incur API charges. Only use synthetic, non-sensitive cases that can be sent to DeepSeek. The selected question, prior conversation, reviewed reference, evidence, answer and citation excerpts leave the machine. No credentials belong in the workbook.

```powershell
$python = '.\backend\.venv\Scripts\python.exe'
$runner = '.\backend\evaluation\run.py'
$review = Get-ChildItem .\data\evaluation\review_*.csv | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (!$review) { throw 'First complete an approved replay as described in backend/evaluation/README.md.' }
& $python $runner judge --results $review.FullName --limit 1
```

The default limit is one new API call. Add --case followed by a case ID to target one conversation. Reuse the same CSV and workbook version to resume. Saved judgments are reused within that review file. The results go to data/evaluation/results/review_*_judge.jsonl. Each line records the case, turn, judge model, ratings, reason and token count. There is no automatic external logging or change to reviewer verdicts.

The judge reviews approved pending factual replies with evidence where interpretation is needed, including translations, paraphrases, omissions and unsupported claims. It skips literal matches with supporting excerpts, errors, language tag mismatches, tickets, behavior flows and flagged sensitive content. Review skipped cases manually. Citation support is limited to the actual returned excerpts and is unmeasured if none were captured. It does not establish full-context faithfulness. High-risk, ambiguous and disputed answers need independent human review. Calibrate against human labels because the same model can produce and judge an answer.

## 10. Phase 3.1 dense retrieval baseline

Run in PowerShell from the au-sahayak root. Start the existing local V2 container using section 8. Save AU_V2.xlsx and finish any refresh before running. Use the existing backend environment with its cached BGE model. No app server, external embedding API, LLM, query rewriting or reranker is used.

```powershell
$python = '.\backend\.venv\Scripts\python.exe'
$runner = '.\backend\evaluation\run.py'
& $python $runner check
# After any workbook or index change, regenerate point labels first.
& $python $runner ingestion --index
# Reuse the latest matching full ingestion report on subsequent runs.
& $python $runner dense
```

The dense command reads first-turn factual questions from Pilot and Main. It compares complete evidence targets with the first ten dense child point IDs. It verifies the workbook fingerprint, point count, record identity and saved anchor text before search. Keep the index frozen across experiments. This check cannot detect every possible change to unrelated vectors. The Website holdout requires explicit selection and approval. Language is the requested answer language from the workbook. Input is the original question even for Hindi and Hinglish.

### Optional targeted runs

```powershell
& $python $runner dense --batch Pilot --limit 5
& $python $runner dense --case C001
# After independent review
& $python $runner dense --approved-only
# Reserve until the final blind evaluation
& $python $runner dense --batch Website --approved-only
```

Use one command at a time. Each writes a separate local report. No match for a selected case or batch stops the command. Add `--langfuse` only when you intend to export anonymous per-case results. The primary score is Recall@10. The saved observation includes the other measured metrics and elapsed time.

### Inspect results and misses

Use the path printed by the runner or read the latest report:

```powershell
$file = Get-ChildItem .\data\evaluation\results\retrieval_dense_*.json | Sort-Object Name -Descending | Select-Object -First 1
$result = Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
$result.cohorts.diagnostic.overall
$result.cohorts.diagnostic.language
$result.cohorts.approved.overall
$result.unavailable
$result.rows | Where-Object { $null -eq $_.first_rank } | Format-Table case,language,question,first_url_rank
```

- Hit@1 and Hit@5 measure whether any required anchor's point appears in the first one or five results. Recall@5 and Recall@10 average the fraction of required anchors found per question. Multiple point IDs for one anchor count once.
- MRR@10 averages the reciprocal of the first matching rank. A miss contributes zero. Precision@5 and nDCG@5 remain null until the team judges the relevance of alternative chunks.
- An expected URL without its labeled passage is a strict miss. Inspect the top ten before calling it an incorrect answer. These are retrieval scores only. Timing includes query embedding and local search after one warm-up, excluding model loading and evidence checks.
- Compare verbatim FAQ wording separately from other questions. Draft scores are diagnostic. Hold the query set and ingestion report fixed for future BM25 and hybrid comparisons.

## 11. Phase 3.2 BM25 sparse retrieval and comparison

Use PowerShell at the repository root. Start the existing V2 container as described in section 8. Save AU_V2.xlsx and pause refreshes. If the workbook or index changed since section 10, run `ingestion --index` first. Both methods need the same full ingestion report. FastEmbed uses cached models. No LLM, chatbot server, web search or re-indexing is needed.

```powershell
$python = '.\backend\.venv\Scripts\python.exe'
$runner = '.\backend\evaluation\run.py'
# Run both for a fresh comparison. Skip dense if the matching baseline exists.
& $python $runner dense
if ($LASTEXITCODE -ne 0) { throw 'Dense evaluation failed.' }
& $python $runner bm25
if ($LASTEXITCODE -ne 0) { throw 'BM25 evaluation failed.' }
```

BM25 uses the application's sparse embedding method and the Qdrant sparse index with IDF. Each original first-turn question is passed unchanged. A query with no sparse terms counts as a miss. The top ten child results are checked against the same point targets as dense search. No page boost, translation, fusion or reranking is applied. The metrics and exclusions follow section 10.

The command selects the latest dense report matching the workbook fingerprint, ingestion run, collection, selected questions, approval flags and targets. If it finds no match, it still saves the BM25 report. Rerun both commands with identical flags to compare them. Use the same selection on both commands, for example `--batch Pilot --limit 5`, `--case C001` or `--approved-only`. Website cases remain reserved unless explicitly selected and approved. Add `--langfuse` only for intentional export of anonymous per-case measurements.

### Inspect the saved comparison

```powershell
$file = Get-ChildItem .\data\evaluation\results\retrieval_bm25_*.json | Sort-Object Name -Descending | Select-Object -First 1
$bm = Get-Content -LiteralPath $file.FullName -Encoding UTF8 -Raw | ConvertFrom-Json
$bm.comparison.baseline
$bm.comparison.cohorts.diagnostic.dense
$bm.cohorts.diagnostic.overall
$bm.comparison.cohorts.diagnostic.delta
$bm.comparison.cohorts.diagnostic.overlap_at_10
$bm.cohorts.diagnostic.language
$bm.rows | Where-Object { $null -eq $_.first_rank } | Format-Table case,language,question,dense_rank
```

For reviewed cases use `approved` in place of `diagnostic`. Delta is BM25 minus dense. Multiply a recall or hit delta by 100 to get percentage points. Overlap lists which cases were found by both methods, each alone, or neither. It does not predict the final fused ranking. Compare retrieval latency after warm-up, separately from chatbot response time.

## 12. Phase 3.3 hybrid retrieval with reciprocal rank fusion (RRF)

Open PowerShell at the repository root. Follow section 8 to start V2 and regenerate ingestion labels if the workbook or index has changed. Keep the index fixed during comparison. Use cached BGE and BM25 models. The commands below run locally without the chat server, generation or an LLM judge.

```powershell
$python = '.\backend\.venv\Scripts\python.exe'
$runner = '.\backend\evaluation\run.py'
foreach ($method in @('dense', 'bm25', 'rrf')) {
    & $python $runner $method
    if ($LASTEXITCODE -ne 0) { throw "Evaluation failed for $method" }
}
```

If matching dense and BM25 reports already exist, only run the last method.

```powershell
& .\backend\.venv\Scripts\python.exe backend/evaluation/run.py rrf
```

The RRF command mirrors the global search in HybridSearcher. It sends both raw question vectors to Qdrant in a single query with the configured RRF_PREFETCH_LIMIT (default 20 per branch). It scores ten results, matching the single-method cutoffs. Empty sparse queries use dense alone. There is no page boost, translation, reranking or parent expansion. The report records how many branches ran. See sections 10 and 11 for eligibility, metric definitions and timing.

Use identical selection flags on all three commands, such as `--batch Pilot --limit 5` or `--approved-only`. The Website holdout requires explicit selection. Add `--langfuse` only for intentional export. This sends anonymous per-case results with Recall@10 as the primary score.

### Inspect the comparison

```powershell
$file = Get-ChildItem .\data\evaluation\results\retrieval_rrf_*.json | Sort-Object Name -Descending | Select-Object -First 1
$rrf = Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
$rrf.cohorts.diagnostic.overall
$rrf.cohorts.diagnostic.language
$rrf.comparison.dense.cohorts.diagnostic.delta
$rrf.comparison.bm25.cohorts.diagnostic.delta
$rrf.cohorts.diagnostic.gained_vs_union
$rrf.cohorts.diagnostic.lost_vs_union
$rrf.rows | Where-Object { $null -eq $_.first_rank } | Format-Table case,language,dense_rank,bm25_rank,question
```

For approved cases replace `diagnostic` with `approved`. Deltas are RRF minus the named baseline. The runner checks model, workbook, collection, ingestion run, case selection, inputs and target IDs. Missing comparisons require rerunning the corresponding baseline with matching flags. Gains are cases found in the fused top ten that neither single top ten contained. Losses had a top-ten hit in at least one single method that did not survive fusion. These are passage matches, not chatbot answer grades.

## 13. Phase 3.4 — Reranking evaluation

Start local V2 Qdrant as in section 8. Run from the repository root with the cached embedding models and MiniLM cross-encoder available. After a workbook or index change, refresh the labels with `ingestion --index` and repeat all four retrieval runs. With matching reports from sections 10–12, only the first command is needed.

```powershell
& .\backend\.venv\Scripts\python.exe backend/evaluation/run.py rerank
```

To refresh the full comparison, keep the same selection flags for every method. For example, append `--batch Pilot --limit 5` to the Python command inside the loop for a small run. Use `--approved-only` once reviewers approve cases. Langfuse export is optional with `--langfuse`.

```powershell
foreach ($method in @('dense','bm25','rrf','rerank')) {
    & .\backend\.venv\Scripts\python.exe backend/evaluation/run.py $method
    if ($LASTEXITCODE -ne 0) { throw "Evaluation failed for $method" }
}
```

The runner retrieves RRF_TOP_K candidates (currently 12) using the same raw question and global RRF search as section 12. It applies the app's cross-encoder and scores the top ten against the same passage IDs. A missing model or missing scores stop the run. No answer generation or LLM judge is needed.

```powershell
$file = Get-ChildItem .\data\evaluation\results\retrieval_rerank_*.json | Sort-Object Name -Descending | Select-Object -First 1
$r = Get-Content $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
$r.cohorts.diagnostic.overall
$r.cohorts.diagnostic.rerank_ms
$r.cohorts.diagnostic.paired_rrf.'10'
foreach ($method in @('dense','bm25','rrf')) {
    $method
    $r.comparison.$method.cohorts.diagnostic.delta
}
$r.rows | Where-Object { $_.before.first_rank -and !$_.first_rank } | Format-Table case,language,question
```

Use `approved` instead of `diagnostic` for reviewed labels. Deltas compare reranking with each matching saved run. The paired counts at 1, 5 and 10 compare the same candidates within this run, avoiding differences between separate searches. A top-ten gain comes from positions 11 or 12 with the current depth. Inspect `rrf_ids`, `reranked_ids` and `cross_scores` for the full order. Use `rerank_ms` for the added ranking time and overall latency for the full retrieval path.

## 14. Phase 3.5 — DeepSeek rewriting and English translation

From the project root, start local V2 Qdrant as in section 8. Set `DEEPSEEK_API_KEY` in the root `.env`. Use the same workbook and indexed ingestion report as sections 10–13. The first run sends eligible first-turn questions including pending diagnostic cases to DeepSeek and consumes credits. Use only synthetic or permitted data. No reference answers, evidence, or target IDs go to the model.

```powershell
# Optional small run
& .\backend\.venv\Scripts\python.exe backend/evaluation/run.py rewrite --batch Pilot --limit 3
# Full run, also resumes interrupted runs
& .\backend\.venv\Scripts\python.exe backend/evaluation/run.py rewrite
```

Run the four methods in section 13 with identical selectors if comparisons are missing. Use `--approved-only` for reviewed rows or `--langfuse` for optional numeric export.

The production router receives the question and language with empty history and page context. English search runs the app's translation step only when needed. The primary English query goes through hybrid RRF alone. Compare against raw RRF to isolate rewriting. Reranking is a separate baseline. Blocked or redacted questions stay local and count as input_guard misses. Clarifications, non-search routes and unavailable English queries also score as misses. A provider routing failure stops the run. Correct the provider issue and repeat the command.

Successful rewrites are cached locally in `data/evaluation/results/rewrite_<hash>.json` by workbook, model and prompts. Move the matching cache out of results before a fresh paid test or after changing routing code. Timings and usage refer to the original saved calls, including up to four concurrent requests. Total latency sums original rewrite and current retrieval time per question. Failed attempts outside the saved rows are excluded.

```powershell
$file = Get-ChildItem .\data\evaluation\results\retrieval_rewrite_*.json | Sort-Object Name -Descending | Select-Object -First 1
$r = Get-Content $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
$r.cohorts.diagnostic.overall
$r.cohorts.diagnostic.language
$r.cohorts.diagnostic.usage
$r.cohorts.diagnostic.rewrite_ms
$r.cohorts.diagnostic.routes
$r.comparison.rrf.cohorts.diagnostic.delta
$r.rows | Where-Object { $_.rrf_rank -and !$_.first_rank } | Format-Table case,question,rewritten_query,rewrite_status -Wrap
```

Replace `diagnostic` with `approved` for reviewed cases. Check the original and rewritten text for changed meaning. Retrieval scores measure passage matches and do not establish translation fidelity or answer quality.

## 15. Phase 3.6 — English rewrite + hybrid RRF + MiniLM

Start local V2 Qdrant as in section 8. From the repository root, run the following with the embedding models and cross-encoder cached locally.

```powershell
& .\backend\.venv\Scripts\python.exe -B -u backend/evaluation/run.py combined
```

This command makes no DeepSeek requests. It requires the saved Phase 3.5 report with the same workbook, selected cases, labels, ingestion run, collection, embedding models and prefetch setting. If missing, run section 14 first with identical flags. That step can spend DeepSeek credits. Use the same selectors for all six methods, including `--approved-only` for reviewed labels. Sections 10–13 provide the other baselines. Add `--langfuse` only to intentionally export numeric results.

Each saved English query is used for both hybrid RRF and the cross-encoder. The runner scores the top ten before and after reranking the same candidates (currently 12). Cases without a search query remain misses and do not contribute to MiniLM timing. There is no page boost, parent expansion, web search or answer generation.

```powershell
$file = Get-ChildItem .\data\evaluation\results\retrieval_combined_*.json | Sort-Object Name -Descending | Select-Object -First 1
$r = Get-Content $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
$c = $r.cohorts.diagnostic
$c.overall
$c.language
$c.routes
$c.rerank_ms
$c.retrieval_ms
$c.paired_rrf.'1'
$c.paired_rrf.'10'
foreach ($method in @('dense','bm25','rrf','rerank','rewrite')) {
    $method
    $r.comparison.$method.cohorts.diagnostic.delta
}
$r.rows | Where-Object { !$_.first_rank } | Format-Table case,language,rewrite_status,rewritten_query -Wrap
```

For reviewed labels use `approved` in place of `diagnostic`. Deltas compare combined scores with separate saved runs. For the isolated reranking effect use `paired_rrf` and each row's `before` ranks since a repeated RRF search can change order. The reported overall latency is an estimate, summing the saved rewrite time and current retrieval time per case. `retrieval_ms` includes embedding, search and reranking. `rerank_ms` isolates MiniLM. Historical tokens under `replayed_usage` are excluded from new usage.

## 16. Phase 3.7 — Parent expansion and final local context

Start V2 Qdrant (section 8). Run from the repository root with the indexed ingestion labels, V2 parent database and a matching Phase 3.6 combined report. The evaluator can reuse a full report for a smaller selection. It reads saved rankings and scores, so it needs no new embeddings, DeepSeek requests or answer generation.

```powershell
& .\backend\.venv\Scripts\python.exe -B -u backend/evaluation/run.py context
```

Optional selectors include `--case C032`, `--batch Pilot --limit 5` and `--approved-only`. Use `--langfuse` only for intentional numeric export. Run the full command last to make the full report the latest file.

```powershell
$file = Get-ChildItem .\data\evaluation\results\retrieval_context_*.json | Sort-Object Name -Descending | Select-Object -First 1
$r = Get-Content $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
$c = $r.cohorts.diagnostic
$r.links
$c.stages
$c.complete
$c.failures
$c.format.PDF.complete
$c.language.hi.complete
$c.timings_ms
foreach ($row in $r.rows) {
    foreach ($a in $row.anchors) {
        if ($a.failure) {
            [pscustomobject]@{CaseId=$row.case; Evidence=$a.evidence; Anchor=$a.number; Failure=$a.failure}
        }
    }
}
```

Use `approved` for reviewed cases. The failure loop includes both cohorts. Match evidence IDs and anchor numbers to the ingestion report identified by `ingestion_run`.

- `links` measures unique replayed Qdrant children whose parent ID maps to the same record in V2 SQLite.
- `child10` and `child_pool` count labeled point matches in the top ten and full candidate list. The parent stage uses the app's deduplication, parent limit and priority sources. It can recover evidence outside the top ten.
- `parent`, `sanitized`, `selected` and `final` measure literal reference passage retention in the expected record after expansion, trimming, confidence filtering and writer source formatting. Matching normalizes case and whitespace while retaining numbers and punctuation. The sanitized and selected stages include matched child excerpts. `text_any_source` relaxes the record requirement.
- `complete` counts questions retaining every required anchor. `lost` and `recovered` compare final source text against child top ten. No-query routes stay in the denominator. Timing covers local expansion through formatting for searched cases, excluding initial Qdrant payload loading.
- This checks the first local writer input for the saved primary query. It excludes additional page-specific searches, compound subqueries, web fallback and answer generation. A missing literal passage warrants review for paraphrases or lost qualifiers. A match alone cannot establish answer correctness.

## 17. Phase 4 — Compare answer generation with golden and retrieved evidence

Run from the repository root with local V2 Qdrant (section 8), the matching indexed ingestion and Phase 3.6 reports, the V2 parent database and `DEEPSEEK_API_KEY` in the root `.env`. Section 16 explains the local context preparation reused here.

**This uses DeepSeek credits.** Each matched question can make two writer calls and up to two judge calls. The first two commands explicitly include unreviewed synthetic questions. Only run them on permitted data. The API receives questions, language, saved rewrite, public AU passages and, for grading, claims and reference criteria. The input guard excludes blocked or redacted questions. The Website holdout stays separate.

```powershell
# Small diagnostic
& .\backend\.venv\Scripts\python.exe -B -u backend/evaluation/run.py generation --include-pending --limit 2

# Full diagnostic, also resumes interrupted runs
& .\backend\.venv\Scripts\python.exe -B -u backend/evaluation/run.py generation --include-pending

# After approval and refreshing the matching upstream reports
& .\backend\.venv\Scripts\python.exe -B -u backend/evaluation/run.py generation --approved-only
```

Approved cases are the default. Select a single case with `--case C032` or use `--batch Pilot`. Limits apply before indexed evidence and routing exclusions. Optional `--langfuse` exports numeric success for each arm. The runner stores completed API outputs in `data/evaluation/results/generation_calls.jsonl` keyed by model, role, schema, prompt and payload. Repeating the same command reuses them. A failed request without a saved response can be billed again. The report's `new_usage` covers successful new calls on that invocation only. Keep these files local.

Both writers use the app's first-draft prompt and claim schema. Only the numbered sources change. The golden arm gets the workbook's source excerpts, the retrieved arm gets the replayed local writer passages. Both use the same saved standalone query. The required answer is a grading input only, though the reference excerpt may itself match that answer. This experiment does not run live repair, approval, web fallback or customer-facing delivery.

A separate DeepSeek request grades each nonempty draft without an arm label. The same model writes and judges, so review disagreements manually. Citation support also requires a contiguous normalized quote in the numbered source. Correctness, completeness, relevance, faithfulness and citation support are reported separately for judged answers. Strict success requires all five to pass. An uncertain rating or abstention cannot pass. A pair with no local writer input is excluded from both arms. Provider failures stop publication of incomplete comparisons.

```powershell
$file = Get-ChildItem .\data\evaluation\results\generation_*.json | Sort-Object Name -Descending | Select-Object -First 1
$r = Get-Content $file.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
$c = $r.cohorts.diagnostic
$c.golden
$c.retrieved
$c.paired
$r.skipped
$r.rows | Where-Object { $_.golden.success -ne $_.retrieved.success } |
    Select-Object case,question,@{n='Golden';e={$_.golden.answer}},@{n='Retrieved';e={$_.retrieved.answer}},@{n='Reason';e={$_.retrieved.scores.reason}} | Format-List
```

Use `$r.cohorts.approved` for reviewed cases. Inspect both arms' claims, quotes and scores before attributing a failure to retrieval. An abstention may be appropriate when evidence is insufficient.

## 18. Phase 5 — Live LangGraph and offline reporting

From the repository root, inspect existing results without model calls. This command reads the saved isolated session store and traces. It never starts the graph.

```powershell
& .\backend\.venv\Scripts\python.exe -B backend/evaluation/run.py live-report --include-pending --label v2-phase5
$r = Get-Content .\data\evaluation\results\live_v2-phase5\report.json -Raw -Encoding UTF8 | ConvertFrom-Json
$r.first_attempt
$r.cohorts.diagnostic
$r.rows | Where-Object verdict -ne review | Format-Table case,turn,reason
```

For future paid runs only, start local V2 Qdrant and configure DeepSeek in the root .env. Use a new label and the same selectors when reporting. A small synthetic run follows.

```powershell
& .\backend\.venv\Scripts\python.exe -B -u backend/evaluation/run.py live --label pilot-live --batch Pilot --limit 2 --include-pending
& .\backend\.venv\Scripts\python.exe -B backend/evaluation/run.py live-report --label pilot-live --batch Pilot --limit 2 --include-pending
```

Live sends permitted questions and context to DeepSeek, may use web fallback, and runs additional repeat and demo support checks. Remove the batch and limit flags for the full set under a fresh label. Omit --include-pending for approved cases only. The runner uses FastAPI in process with three concurrent sessions, isolated writable databases and local traces. It skips the administrative scheduler. The saved trial skipped answer caching. New runs use the configured cache policy. Use a new label after changes. Keep results private.

Repeating live with identical flags resumes unfinished sessions. Optional --retry-unavailable costs additional tokens and replays safety outages over HTTP/1.1. The original run remains in sessions.jsonl. The report uses the latest session per case, with first-attempt counts separately. Probes stay outside workbook scores. The original v2-phase5 run predates the explicit button probes.

Review means ungraded. Missing required citations or missing consent controls are structural failures. Technical failures are separate. Literal evidence matches and language tags do not prove answer quality. Usage covers latest workbook turns only and excludes earlier attempts and probes. Timings reflect concurrent local load.

## 19. V2 deployment candidate

Restart the API after changing the environment. Use LIVE_CHAT_PROVIDER=deepseek, DEEPSEEK_API_KEY, GROQ_API_KEY and LLM_MODEL_NAME for the backup Groq model. With DeepSeek selected, LLM_FALLBACK_MODEL_NAME is unused. GROQ_FAILOVER_ENABLED and ANSWER_CACHE_ENABLED default to true. Set either to false to disable it. Check /health for llm_provider, llm_route, fallback_configured, answer_cache_enabled and qdrant_available. These fields show local readiness, not credential validity.

The answer cache is limited to eligible public FAQs after input checks. It excludes financial terms matched by policy, sensitive queries, session history, pending requests, support choices and fresh web answers. Routing still runs on cache hits. Verify a repeat in a new session with identical page and language. Use the same V2 index and parent store, private persistent operational storage, HTTPS and explicit allowed origins. See [V3 roadmap](V3_ROADMAP.md).

## 20. Phase A Step 07 — Offline MiniLM comparison

Run from the project root in PowerShell.

```powershell
& backend/.venv/Scripts/python.exe -B -X utf8 backend/evaluation/run.py selective
```

This reads the workbook, indexed ingestion report, combined rankings and their linked rewrite snapshot in `data/evaluation/results`. It requires matching workbook and ingestion versions. No running database, model download, provider key or Langfuse export is needed. Use `--batch Pilot` for a subset or `--approved-only` for verified rows when available.

Open the newest `retrieval_selective_*.json`. For each case the runner compares the same pre-rerank IDs with the saved MiniLM order. The selective arm uses MiniLM when the leading two RRF chunks belong to different source records. The rewrite report supplies point metadata only. Empty pools remain misses. Compare diagnostic and approved results separately, including language and format breakdowns. Latency estimates include the saved rewrite and retrieval times and subtract skipped reranking. They exclude answer generation, network delivery to the user and UI rendering. Live retrieval settings are unchanged.

## Phase B Step 10 — Production configuration

From the repository root in PowerShell, create a private copy once.

```powershell
if (-not (Test-Path .env.production)) { Copy-Item .env.production.example .env.production }
```

Set API_DOMAIN to the API hostname without a scheme. Replace the example origin with the exact HTTPS Vercel origin in the JSON array, without a trailing slash. Use separate random secrets of at least 32 characters for ADMIN_SECRET_KEY, QDRANT_API_KEY and POSTGRES_PASSWORD. Fill DEEPSEEK_API_KEY and GROQ_API_KEY. Keep literal values without variable interpolation. Leave tracing off unless a Logfire write token is configured.

Run the offline check after editing. It checks configuration only and makes no provider or database requests.

```powershell
Push-Location backend
try { & .\.venv\Scripts\python.exe -B -m app.config ../.env.production } finally { Pop-Location }
```

Keep the private file outside Docker images and Git. Inject AU_ENV=production and backend settings into the API container. This disables local dotenv reads. Route Vercel's same-origin API requests through Caddy to backend:8000. Keep qdrant:6333 and postgres:5432 private. Map QDRANT_API_KEY to QDRANT__SERVICE__API_KEY on Qdrant. The API takes the restricted app password only. See Step 16 for database setup. Parent documents and ingestion state still use SQLite under /app/data. Mount the matching V2 files before starting.

## Phase B Step 11 — Backend image

Use Docker Desktop in Linux container mode or an amd64 Linux Docker host. From the project root run

```powershell
docker build --platform linux/amd64 -f backend/Dockerfile -t au-sahayak-backend:v2-step11 .
docker run --rm --network none au-sahayak-backend:v2-step11 python -m pip check
docker run --rm --network none --security-opt seccomp=backend/chromium-seccomp.json au-sahayak-backend:v2-step11 chromium --headless --dump-dom about:blank
```

The build downloads dependencies and BGE, BM25 and MiniLM. CPU inference loads them offline from /opt/models. Keep this path separate from /app/data. A model change requires rebuilding the image and checking compatibility with the V2 collection. The build uses backend/requirements.lock for the Linux runtime. Refresh its pins when runtime imports change, including scraper packages. Keep playwright-core aligned with frontend/package.json.

The API runs as UID 10001 with one Uvicorn worker on port 8000. Provide writable storage for that UID, inject the production environment at runtime and connect Qdrant before checking /health. The image contains no live index or production secrets. Use the Compose configuration in Step 12 for the full stack.

Browser refresh requires the host-side [Playwright v1.55.0 seccomp profile](https://github.com/microsoft/playwright/blob/v1.55.0/utils/docker/seccomp_profile.json) included as `backend/chromium-seccomp.json`. For Compose in the repository root, set `security_opt: ["seccomp=./backend/chromium-seccomp.json"]` on the API service. The default profile blocked Chromium namespace creation on Docker Desktop. Retest on Linux before live crawling. See [Playwright's Docker guidance](https://playwright.dev/docs/docker).

## Phase B Step 12 — Production Compose

Use `compose.production.yaml` explicitly. The existing `docker-compose.yml` remains for local Qdrant. Keep the production file private. Set FRONTEND_DOMAIN to the Vercel hostname without a scheme and CHAT_ALLOWED_ORIGINS to the matching single HTTPS origin. API_DOMAIN is the separate public API hostname pointing at EC2. Run the Step 10 check first. Avoid shell overrides of these settings. Use `config --quiet` to keep secrets out of terminal output.

From the repository root, validate or build without starting services.

```powershell
.\backend\.venv\Scripts\python.exe scripts/deploy.py production check
.\backend\.venv\Scripts\python.exe scripts/deploy.py production build
```

On the deployment host only, after DNS, firewall, budget and storage checks, start the stack and inspect it.

```powershell
.\backend\.venv\Scripts\python.exe scripts/deploy.py production start
.\backend\.venv\Scripts\python.exe scripts/deploy.py production status
.\backend\.venv\Scripts\python.exe scripts/deploy.py production health
```

- Only Caddy publishes TCP 80 and 443. The Vercel proxy must preserve Origin and same-origin browser headers. Caddy forwards the configured frontend hostname. Uvicorn trusts forwarded headers only from 192.168.245.2. Check for subnet overlap before launch. Keep that address outside the dynamic pool.
- Compose checks /health/live independently of collection availability. Internal /health must return 200 after restore. Verify vector counts and parent links separately before routing traffic. Public routes are chat sessions and authenticated admin endpoints. Health, telemetry and docs stay private.
- Qdrant and PostgreSQL share an internal network with the API. The one-time prepare-storage service creates the application role. The API connects with that role. Protect data volumes and keep the Compose project name stable. Use `.\backend\.venv\Scripts\python.exe scripts/deploy.py production stop` to stop without deleting named volumes.

## Phase B Step 13 — Local and production storage

Local development still uses the Section 1 launcher, root `.env`, local V2 files and Qdrant on port 6337. Run `powershell.exe -NoProfile -File .\scripts\start.ps1` from the project root with Docker Desktop running. Keep production variables out of the local shell. Changes to the two deployments do not sync automatically.

| Production volume | Mount | Verified after replacement |
| --- | --- | --- |
| api_data | /app/data | Raw file, SQLite ticket and session |
| vectors | /qdrant/storage | Dense and sparse vectors with payload |
| postgres_data | /var/lib/postgresql/data | SQL row |
| caddy_data | /data | Local CA certificate |
| caddy_config | /config | Autosaved Caddy configuration |

Use the same Compose project name and Docker host when recreating services. To inspect the volumes without changing them, run

```powershell
docker volume ls --filter label=com.docker.compose.project=au-sahayak-production
```

Ordinary Compose down and up retain these volumes. Avoid `down --volumes` and volume pruning on production. Keep verified backups outside the host before replacing the EC2 disk. The image supplies the models. Keep the host-side Caddyfile, browser profile and private environment file available separately.

## Phase B Step 14 — Verify a V2 Qdrant backup locally

With Docker Desktop and the existing V2 server on port 6337 running, pause ingestion and other collection writes. Run from the project root in PowerShell.

```powershell
& .\backend\.venv\Scripts\python.exe -B -u .\scripts\verify_snapshot.py
Get-ChildItem "$env:LOCALAPPDATA\AU-Sahayak\backups\v2"
```

Each run creates a new collection snapshot on Qdrant and downloads it outside Git and OneDrive. Allow space for both copies and a temporary restore. The script checks the archive's SHA-256, restores it into an empty same-image container using a temporary loopback port, and compares every point with the source. It stops the disposable server and writes a matching `.verified.json` on success. The source collection is never restored over. Keep the archive private.

Preserve the matching parent documents and ingestion state before the next refresh. The Qdrant archive alone cannot restore those files. If the index changes first, take a new matched set before deployment.


## Phase B Step 15 — PostgreSQL knowledge migration rehearsal

Start Docker Desktop, pause refresh and keep the SQLite databases idle. Use the Step 14 snapshot from the same revision. The pinned PostgreSQL image in Compose and the local V2 Qdrant image must already be available. From the repository root in PowerShell run

```powershell
& .\backend\.venv\Scripts\python.exe -B -u .\scripts\migrate_knowledge.py
Get-ChildItem "$env:LOCALAPPDATA\AU-Sahayak\backups\v2"
```

The script uses the latest Step 14 verification report by default. Alternatively pass its .verified.json path as the only argument. It copies parent_chunks.db and ingestion_state.db, checks their hashes before and after, migrates to disposable PostgreSQL 17 and restores a custom-format dump into a second database. It compares all fields, checks each restored Qdrant child against the parent and ingestion point list, and verifies the Step 14 fingerprint. Expect a matching .pgdump and .knowledge.json alongside the snapshot. Outputs are never overwritten. Use a fresh Step 14 snapshot for a new revision.

Keep the three artifacts and Step 14 report private and together. The dump includes knowledge tables and cache publication state only. Step 16 configures separate operational tables. The knowledge runtime switch and EC2 restore remain pending.

## Phase B Step 16 — Operational storage

Local development defaults to SQLite. Keep your existing local .env and Section 1 launcher. For an existing private .env.production, add `OPERATIONAL_DB=postgres` and set `POSTGRES_APP_PASSWORD` to a separate random secret of at least 32 characters. Keep POSTGRES_PASSWORD for the database administrator. Reserve au_runtime for the restricted role. Do not use it as POSTGRES_USER.

Run the Step 10 preflight, then rebuild the backend and start Compose using Step 12. The prepare-storage task should exit with code 0. It creates the operations schema and provisions the runtime role. The API initializes its own tables there. Existing local chat history, tickets, cache entries and analytics stay local.

```powershell
.\backend\.venv\Scripts\python.exe scripts/deploy.py production status
.\backend\.venv\Scripts\python.exe scripts/deploy.py production health
```

Expect `postgres True`. Check Qdrant readiness separately. The API reports storage unavailability without writing to local SQLite as a fallback. Use synthetic sessions and tickets in an isolated stack to rehearse replacement. Verify the same browser cookie, conversation history, ticket resolution, cache scope, hit count and telemetry after recreation. Back up the operations schema as well as the knowledge files before removing the host.

## Phase B Step 17 — Incremental refresh recovery

Use the staff dashboard to retry a failed refresh after resolving its reported error. A retry reads the latest inputs. Keep the active V2 storage volume, including the parent database, ingestion state, pending_embeddings and ingestion_state.publication.json. The journal lists affected records and points. Its presence alone does not indicate failure. The next run checks the SQLite commit receipt and discards the journal if the previous writes committed.

Before index writes, the old cache remains usable. Once publication starts, cached answers stay disabled until a successful commit and revision change. After interruption, a retry can reuse saved embeddings, reconcile changed or reverted inputs and remove unfinished writes. A committed refresh interrupted before cache activation can reopen the cache on retry without embedding again. Do not manually remove the revision fence.

For a repeat rehearsal, use fresh isolated volumes, synthetic sources and a private Qdrant collection. Compare the exact child IDs, parent IDs, record IDs, payload text and ingestion point lists after each retry. Check a mixed change, a no-op, missing vectors and parents, blocked stale writes and an empty snapshot. Stop the test worker before publication, after Qdrant writes, after parent writes and after the SQLite commit. Retry with identical, changed and reverted inputs. Never inject those failures into the live service.

## Phase C Step 18 — HTTPS and origin checks

Local development still uses Section 1. The launcher binds Uvicorn to loopback and disables proxy header interpretation. Vite preserves the original Host on port 5173. Local API docs stay available.

For production set API_DOMAIN and FRONTEND_DOMAIN to distinct lowercase hostnames. Set CHAT_ALLOWED_ORIGINS to a JSON array with exactly one entry matching https:// followed by FRONTEND_DOMAIN, without a path, port or trailing slash. Use the private .env.production file and run the Step 10 validation. Rebuild before starting Step 12. Compose sets FORWARDED_ALLOW_IPS to the fixed Caddy address 192.168.245.2. Keep that address in sync with the network and startup validator if the subnet changes.

Caddy redirects plain HTTP, sets a one-day HSTS policy on the API host and forwards the configured frontend host. The API checks HTTPS, Host, Origin and browser fetch metadata before routing. Use relative paths from the frontend and preserve the browser headers through Vercel. Browser writes need the approved Origin or same-origin fetch metadata. Session changes still require the CSRF token and owner cookie. The internal /health probe uses HTTP inside the network and is unavailable through Caddy.

After deployment verify the HTTP redirect and certificate using the real API hostname. Through the public frontend, check a session POST returns 201, a cookie-authenticated GET returns 200, and an unapproved Origin returns 403. Verify the secure cookie remains scoped to the frontend and that no proxy caches session data. Local rehearsal used Caddy's temporary CA only.

## Phase C Step 19 — Staff access

Open [the local dashboard](http://localhost:5173/admin) and enter ADMIN_SECRET_KEY from the private root .env. The dashboard submits it once to POST /api/admin/session. Subsequent requests send the HttpOnly SameSite=Strict session cookie and an in-memory X-CSRF-Token. Production requires HTTPS. Direct use of the permanent key on administrative routes no longer works.

Sign out to revoke the session. Sessions expire after 30 minutes even while polling. Reloading the page requires signing in again. Signing in through another tab replaces the current browser session. Restarting the single API worker ends all staff sessions. Never put the staff key into a frontend variable, URL or screenshot. After changing the key restart the backend.

## Phase C Step 20 — Request limits

Start the single API worker as usual with `powershell.exe -NoProfile -File .\scripts\start.ps1` from the project root. Restart an existing worker after editing `backend/app/api/limits.py`. Restarting clears staff sessions and counters.

| Request group | Per IP per rolling minute | Total per rolling minute | Concurrent per IP / total |
| --- | ---: | ---: | ---: |
| Staff sign-in | 5 | 60 | 2 / 4 |
| New chat sessions | 12 | 120 | 3 / 8 |
| Chat submissions including legacy chat | 15 | 60 | 2 / 2 |
| Event streams | 60 | 300 | 6 / 24 |
| Index refresh, ingestion and publication | 4 | 20 | 1 / 1 |
| Other staff and telemetry | 90 | 600 | 4 / 8 |
| Other widget traffic | 240 | 1800 | 8 / 16 |

All admitted attempts count, including invalid requests. HTTP 429 with `rate_limited` gives the remaining wait in Retry-After seconds. For `capacity_busy`, wait at least two seconds before retrying. Keep the same conversation. Only `turn_limit` requires a new conversation. Chat slots cover background generation. The existing index lock protects long-running refresh jobs after HTTP acceptance. Health probes and OPTIONS bypass these quotas.

Local smoke check without model calls, using an isolated local API worker with an unused login budget. Run in PowerShell 7. Expect five 401 responses with a configured staff key, then 429. Wait 61 seconds and expect 401 again. This uses the local sign-in allowance.

```powershell
$uri = 'http://localhost:5173/api/admin/session'
$headers = @{ Origin = 'http://localhost:5173' }
1..6 | ForEach-Object {
    $r = Invoke-WebRequest -Uri $uri -Method Post -Headers $headers -SkipHttpErrorCheck
    $r.StatusCode
    $r.Headers['Retry-After']
}
Start-Sleep -Seconds 61
(Invoke-WebRequest -Uri $uri -Method Post -Headers $headers -SkipHttpErrorCheck).StatusCode
```

Use an origin in CHAT_ALLOWED_ORIGINS. For Vite use http://localhost:5173 for both the URI origin and Origin header. The API uses Uvicorn's resolved peer. Vite and shared proxies can pool clients under one address. Verify this in staging before tuning the limits. Keep one worker until quotas and staff sessions use shared storage.

## Phase C Step 21 — Separate deployment credentials

Local development keeps the root .env and scripts/start.ps1. Staging and production use separate hosts because both stacks bind ports 80 and 443 and reserve the same private subnet. Each has its own Compose project and named volumes. Keep each private file on its own host, outside synced folders, readable only by the deployment account (Linux mode 600). Use a trusted secrets manager for transfer. Do not paste credentials into chat, Git, Vercel, command lines or screenshots.

From the repository root, use the backend Python environment with the locked dependencies. On Linux substitute the backend Python executable for the Windows path shown here.

```powershell
if (-not (Test-Path .env.staging)) { Copy-Item .env.staging.example .env.staging }
# Fill the private file on the staging host before running this check.
.\backend\.venv\Scripts\python.exe scripts/deploy.py staging check
```

For production follow Step 10 and run Step 12 using the production target. The wrapper accepts check, build, start, status, health and stop. It targets the default Docker engine on the deployment host. It checks the chosen file and filters inherited environment variables. Avoid raw Compose commands that print expanded settings. The backend receives credentials as runtime environment variables, visible to Docker administrators.

Issue new provider keys, database passwords, staff key, Qdrant key and optional Logfire write token for each deployment. Use random hex for generated secrets and literal single-line values without dollar signs. Keep the two environment hostnames distinct from the other deployment. Preflight detects reuse only when files coexist. On separate hosts verify key separation in the provider consoles. Never copy production secrets to staging for comparison. Keep tracing off or use production mode with the matching Logfire project. Browser builds require no API credentials.

Rotate exposed credentials at the issuer and update the private file. Coordinate database password changes with the existing database roles before restarting. Run check, start and health, then revoke superseded credentials. Rebuild the image after code changes.

## Phase C Step 22 — Live provider budgets

Open [Staff dashboard](http://localhost:5173/admin), sign in and select Overview → Provider limits. The board polls every five seconds. Warnings start at 80% and the server logs threshold crossings and rejected attempts. There are no external notifications. A request may be refused before 100% if its reservation would exceed the remainder.

| Setting | Default | Meaning |
| --- | ---: | --- |
| DEEPSEEK_DAILY_CENTS | 25 | Estimated USD cents per UTC day |
| DEEPSEEK_DAILY_REQUESTS | 500 | Attempts per UTC day |
| DEEPSEEK_RPM | 30 | Attempts per rolling minute |
| GROQ_DAILY_REQUESTS | 100 | Attempts per UTC day |
| GROQ_RPM | 10 | Attempts per rolling minute |
| GROQ_DAILY_TOKENS | 200000 | Input plus output per UTC day |
| GROQ_TPM | 8000 | Input plus output per rolling minute |

To change a limit, set its integer value in the root .env and restart the local API. Zero blocks that provider. Add these seven entries to older private deployment files from the matching example, then run the deployment check and recreate the backend. Each deployment has an independent budget. Never share keys across environments.

These are live API controls. A chat can use several calls. Standalone evaluation, other processes and prior account usage are outside these counters. DeepSeek uses a conservative reservation based on prompt bytes and maximum output, then applies [Flash peak prices](https://api-docs.deepseek.com/quick_start/pricing) of $0.30 per million uncached input, $0.006 cached input and $1.20 output tokens. Check rates before launch. Groq uses a prompt estimate and reported token counts. Verify [Groq account limits](https://console.groq.com/docs/rate-limits) before deployment. Browser tool charges are outside the estimate. The provider invoice remains authoritative.

The live worker stores timestamps, provider names, counts and reservations in SQLITE_DIR/provider_usage.db. The next reservation prunes entries older than 24 hours. Preserve this file across restarts. Missing usage retains the reservation. If storage fails, calls are blocked. A blocked primary may use the independently limited backup. If both budgets are unavailable, check the logs and wait for capacity. Do not delete the ledger to reset limits.

## Phase C Step 23 — Local V2 recovery set

Use Docker Desktop and the local V2 SQLite profile. Keep Qdrant running on 6337. Pause refresh, ticket changes, chat and other writers until verification finishes. The script checks the file inventory and live collection before and after, and rejects unfinished publications. It uses an existing verified Step 14 snapshot only if its full point fingerprint matches the current collection. When the revision changes, run Step 14 first. That separate step creates a snapshot on the server.

From the project root run the following in PowerShell. Allow space for the backup and temporary databases.

~~~powershell
& .\backend\.venv\Scripts\python.exe -B -u .\scripts\backup.py
~~~

Keep the printed SHA-256 separately. Only a set with a completed manifest and trusted checksum is eligible for recovery. To repeat the isolated restore without connecting to the original databases, use the exact set name and digest from the successful run.

~~~powershell
$set = Join-Path "$env:LOCALAPPDATA\AU-Sahayak\backups\v2" (Read-Host 'Verified set name')
$expected = Read-Host 'Saved manifest SHA-256'
if ((Get-FileHash -LiteralPath (Join-Path $set 'manifest.json') -Algorithm SHA256).Hash -ne $expected) { throw 'Manifest mismatch' }
& .\backend\.venv\Scripts\python.exe -B -u .\scripts\backup.py --verify $set
~~~

The recovery set includes the native Qdrant snapshot, SQLite knowledge and operational files, refresh status, fingerprint, raw JSON and PDF sources, a PostgreSQL knowledge dump and file checksums. SQLite backup runs on private copies with any WAL pages. The drill checks restored file hashes, integrity, foreign keys, full PostgreSQL rows and every vector, payload, ingestion reference and parent. It needs the recorded Docker images locally. It never promotes a restore into the running application.

This host uses SQLite for sessions, tickets, cache and telemetry. The PostgreSQL dump is a migration rehearsal using copies of the knowledge tables. Once production uses PostgreSQL, take a separate native dump of the live operations schema during the same maintenance window, restore it to an isolated database and verify tables, sequences and runtime permissions before relying on it. Keep the provider ledger with the matching data volume. Never mix revisions or restore an old ledger without reconciling current provider usage.

The local set contains private chat and support data in plaintext. Keep it out of Git and shared folders. Before deployment, arrange encrypted off-host storage, controlled access, retention and scheduled restore drills. Back up secrets separately. Verify recovery on a separate host before any cutover.

## Phase C Step 24 — Health and recovery

With the local backend running, check the process and its cached readiness separately.

~~~powershell
Invoke-RestMethod http://127.0.0.1:8001/health/live
Invoke-RestMethod http://127.0.0.1:8001/health | ConvertTo-Json -Depth 4
Get-Content run-logs/backend.err.log -Tail 100 | Select-String 'Service alert|Provider cooldown|Provider recovered|monitor cycle'
~~~

Compose checks the process endpoint. Keep both health URLs internal. For deployment readiness inspect /health on the private network. A running process can return HTTP 503 on readiness while storage is being restored. A 200 with degraded status means a secondary dependency or route needs attention. HTTP 503 also covers critical storage failure, no eligible generation route or results aged 60 seconds or more. Status reports do not prove model credentials, write access or answer quality.

Every 15 seconds after the last cycle, the worker reads Qdrant collection metadata, parent and ingestion records, operational tables and the provider ledger. A failed check gets one retry after 250 ms. The next successful cycle clears the alert. No automatic data repairs, restarts or ticket replays occur. Check connectivity, volumes and credentials before considering restoration.

Provider states use real traffic and recent budget counts. An eligible route has no known block. After cooldown one ordinary model request tests recovery. Concurrent calls can use the backup. Failed trials pause again. A budget reservation can still fail for a large request. Monitoring itself sends no prompts.

Sign in to the staff dashboard for alerts. If board storage fails the UI can still read /api/admin/health with the staff session and CSRF token. Logs and dashboard alerts are local. Arrange external monitoring for total process or host failure before public launch.

## Phase C Step 25 — Privacy and retention

Use synthetic data only. In the local widget enter a dummy email using the reserved example.invalid domain. Verify that the assistant warns against sharing personal details, that no raw message appears in saved history and that the staff provider counters do not increase. Do not use an actual OTP, account identifier or access token. An ordinary question may invoke a paid model.

The widget requires the owner cookie. Mutations also require same-origin evidence and a matching CSRF token. The staff dashboard requires a separate session and CSRF header. Private turns reject detected sensitive input before classification, search and cache reuse. New telemetry rows omit session identifiers. New ticket clusters retain screened issue summaries and the aggregate count, without separate raw query samples, session IDs or page lists. Existing ticket records are preserved.

The deployment worker checks expiry every 15 minutes while running. These are proposed operational defaults subject to approval.

| Data | Expiry |
| --- | --- |
| Widget sessions and dependent turns | Access ends 30 minutes after creation. The next sweep removes expired sessions and turns. |
| Staff sessions | 30 minutes or immediate sign-out. In-memory only. |
| Semantic cache and provider ledger | 24 hours |
| Telemetry rows | 30 days |
| App trace files | Seven days since last modification, restricted to daily JSONL files |
| Tickets and published knowledge | No automatic deletion. Review under the approved support policy. |

Local development keeps existing expiry checks and on-use cleanup. The deployment sweep is disabled locally. It does not purge unrelated files, backups, historical legacy tables, server logs or remote telemetry. Use separate retention controls for those systems. Monitor for retention sweep errors in backend logs. SQL deletion is logical removal and does not guarantee physical erasure.

The API suppresses raw access logs. Application filters remove detected secrets, URLs and identifiers, and traces use a hashed turn key. The standard launcher writes to run-logs. For the Step 25 verification restart, use the newest backend-privacy-*.err.log and backend-privacy-*.out.log files. Do not publish historic logs. Review [OWASP logging guidance](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html) before enabling external log collection.

## Phase D Step 26 — Review the release contents

From the repository root, inspect what Git already tracks, new candidates and staged paths. These commands do not stage, commit or publish files.

~~~powershell
git status --short
git ls-files --others --exclude-standard
git ls-files --cached --ignored --exclude-standard
git ls-files -- data/
git diff --check
git diff --cached --check
git diff --cached --name-status
~~~

The tracked-and-ignored list should be empty. Only data/README.md should be tracked under data/. Check the staged contents again after selecting the release files. Do not print sensitive contents into shared logs. Git ignore rules do not remove previously tracked files or protect forced additions.

Keep the four environment templates free of credentials. Include the backend requirements lock, Dockerfile and its ignore file, Chromium profile, Compose and Caddy configurations, frontend lockfile, application code, deployment scripts and evaluation runner. Keep private environment files, credentials, local databases, model caches, evaluation datasets, telemetry, generated reports and backup sets out of the release. A source-only checkout requires the separate V2 data setup above.

Before pushing, confirm the branch, remote, author and intended tag. If a private credential ever appears in history, revoke it first and coordinate any history rewrite with the team.

## Step 28 — GitHub Actions

[Open Actions](https://github.com/sajaldhuriya/au-sahayak/actions/workflows/ci.yml). Pull requests to main and pushes to main run frontend and backend jobs. For a manual check select main, choose **checks** and leave the SHA blank. Builds download dependencies and models. The eight tests run without network access, LLM credentials or production data. CI publishes no image.

To repeat the checks locally, run the frontend install and build from `frontend`. From the repository root in Bash with Docker running, use the commands below.

```bash
(cd frontend && npm ci --ignore-scripts --no-audit --no-fund && npm run build)
export GITHUB_SHA=$(git rev-parse HEAD)
docker build -f backend/Dockerfile -t "au-sahayak-ci:$GITHUB_SHA" .
docker run --rm --network none -e AU_ENV=local   -v "$PWD/backend/tests/test_smoke.py:/app/backend/test_smoke.py:ro"   -v "$PWD/admin_scraper/test_browser_pdf.py:/app/admin_scraper/test_browser_pdf.py:ro"   -v "$PWD/admin_scraper/test_pdf_discovery.py:/app/admin_scraper/test_pdf_discovery.py:ro"   "au-sahayak-ci:$GITHUB_SHA" python -m unittest -v test_smoke admin_scraper.test_browser_pdf admin_scraper.test_pdf_discovery
```

### Before enabling a backend deployment

1. Create separate GitHub environments named `staging` and `production`. Restrict both to main and configure required reviewers if available. Protect main and require the frontend and backend checks. A manual request alone does not enforce independent review.
2. Use a separate host per environment with Docker Compose, a clean main checkout in `/opt/au-sahayak`, read-only Git access, a configured `backend/.venv`, the matching private environment file and restored databases. Keep application keys on the host. Configure environment secrets `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_KEY` and `DEPLOY_KNOWN_HOSTS` using a separately verified SSH host key.
3. Leave repository variables `ALLOW_STAGING` and `ALLOW_PRODUCTION` unset until authorized. Enable only the intended target with the value `true`. After staging verification, production needs its own authorization.
4. To request deployment, select main, the approved target and the full current main SHA. A mismatch skips deployment. Both checks must pass. The host rejects stale commits and local changes, then rebuilds the checked revision and runs Compose. This is a fresh server build, so the resulting image may differ from the CI build. The health check fails on degraded or unavailable service. A failed check after startup requires operator review and does not automatically roll back. Frontend deployment is separate.

### Mumbai staging with Session Manager and Parameter Store

Keep the personal staging host on m7i-flex.large. Use an approved instance such as m6i.large in the organizer account only after access is granted. Use their SSO and MFA, assigned permissions and budget there. Never transfer private keys or reuse personal credentials. Use public or synthetic data only.

1. Review scripts/ec2-access.yaml. In Mumbai CloudFormation, upload the template for stack au-sahayak-staging-access with Environment staging and your Owner tag. This creates an IAM role and instance profile only. Use an organizer-provided equivalent if required. Tag the instance and volume with Owner and Project. Preserve any existing role permissions needed by the host.
2. In EC2 choose Actions > Security > Modify IAM role and select the stack's InstanceProfile output. The human operator separately needs permission to start a session. Check SSM Agent and outbound HTTPS to Systems Manager. Keep SSH restricted to My IP until Connect > Session Manager works in a separate session. Then remove inbound port 22 after confirming recovery access. Keep database ports private.
3. Use sudo -iu ubuntu for the existing checkout and read-only GitHub deploy key. Leave ALLOW_STAGING and ALLOW_PRODUCTION unset. The existing GitHub deployment job still requires SSH. Use manual deployment from the session with a reviewed revision containing these changes, AWS CLI v2, the backend virtual environment and Docker access.
4. An authorized operator should create Standard SecureString parameters in Mumbai under /au-sahayak/staging/ using the default aws/ssm key. Use ADMIN_SECRET_KEY, QDRANT_API_KEY, POSTGRES_PASSWORD, POSTGRES_APP_PASSWORD, DEEPSEEK_API_KEY and GROQ_API_KEY as leaf names. Add LOGFIRE_TOKEN only for Logfire export. Securely migrate existing values, preserving database passwords. Use separate provider credentials per environment. Verify migration before clearing secret values in .env.staging, leaving the names and equals signs. Set API_DOMAIN, FRONTEND_DOMAIN and CHAT_ALLOWED_ORIGINS to real staging settings.
5. From the repo run backend/.venv/bin/python scripts/deploy.py staging check --ssm before any startup. Include --ssm on every subsequent deployment operation. The script reads secrets via the instance role. Docker administrators can inspect container environments. Never share raw Compose configuration or logs containing credentials.
6. Review credit eligibility and actual billing daily. Stop idle EC2 instances. EBS storage continues to accrue costs. Budget notifications alone cannot stop usage.
