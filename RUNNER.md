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
.\backend\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt -r backend/evaluation/requirements.txt
py -3.13 -m venv admin_scraper/.venv
.\admin_scraper\.venv\Scripts\python.exe -m pip install -r admin_scraper/requirements.txt
npm.cmd ci --prefix frontend
```

Set your own ADMIN_SECRET_KEY and the chosen provider key in the root .env before using those features. The template defaults to Groq. For the optional live trial select deepseek and set DEEPSEEK_API_KEY. Keep tracing off unless configured deliberately. For Logfire install backend/observability-requirements.txt in the backend environment.

### Prepare an isolated V2 index

The repository does not include source data. Obtain the team's approved [V2 raw snapshot](data/README.md) and place it under data/indexes/v2_cpu/raw/. Check its manifest and hashes. If the snapshot is unavailable, you can still inspect the code and type-check the frontend. Do not run ingestion on empty sources.

For an initial build only, on a machine with no V2 container, volume or index database, pick the team's Qdrant image tag and use these commands. Initial model downloads and CPU embedding can take considerable time. Run with the backend stopped.

```powershell
$index = 'data/indexes/v2_cpu'
foreach ($name in 'au_bank_rag_clean.json','pdf_selection.json','pdf_cache/discovered') {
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

backend/scripts/run_ingestion.py invokes the same CLI. The separate build_v2_cpu.py reproduces a specific historical 314-PDF batch and requires its original report files and cached models. Do not use it for routine refreshes.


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

## 3. Run backend tests

```powershell
Push-Location .\backend
try {
    .\.venv\Scripts\python.exe -m pytest -q
} finally {
    Pop-Location
}
```

This is the backend test suite. The full RAG evaluation is a separate workflow.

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

The dashboard worker uses the configured V2 source directory. The standalone scraper defaults to `data/raw/`. Running the standalone scraper alone does not refresh the live V2 index.

## 6. Discover and prepare PDFs separately

Use section 5 for routine V2 refreshes. These maintenance commands update files on disk. Run them separately from a dashboard refresh. See [PDF discovery and verification](PROJECT_GUIDE.md#pdf-discovery-and-verification) for selection rules and limitations.

### Discover links

From the project root, run a standalone sweep to revisit pages with unchanged dates, other languages and pages outside the normal HTML scope. It opens Chrome and writes the catalogue under `data/raw/` by default.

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
$standaloneRaw = Join-Path (Get-Location) 'data\raw\au_bank_rag_clean.json'
if (-not (Test-Path -LiteralPath '.\data\raw\pdf_candidates.json')) {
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

Review `data/raw/pdf_selection.json` for statuses, errors and page methods. Compare any `.review.json` drafts beside the archived PDFs with the originals. Preparing a batch does not generate embeddings.

### Optional English OCR

Place Tesseract's `tessdata_fast/eng.traineddata` file in `data/tessdata/`, or set `TESSDATA_PREFIX` to the directory containing that file before starting the backend or running the queue. Review OCR output manually before using it as evidence.


## 7. Check the chatbot manually without Python

1. Start the app using section 1. Open [the local chatbot](http://localhost:5173). Work in a copy of [manual_review.csv](data/evaluation/manual_review.csv) in Excel. Save the working copy as XLSX to preserve notes. Keep the original datasets unchanged.
2. Filter split to development. Try a few rows first. Reserve validation for comparisons and test for a later independent check. Each live message may use API credits.
3. Start a fresh chat for each row. Select the language and corresponding page when available. If the page cannot be reproduced, record that limitation. Send any history first in the same session, then the question. Use synthetic data only. Never submit a real ticket.
4. Record the answer and citation before viewing the [review targets](data/evaluation/shared/questions/step_6d_candidate_01/questions.csv). Match by id. Check action, review_target and source_urls. Use evidence_keys to locate the [evidence](data/evaluation/shared/evidence/step_6d_candidate_01/evidence_review.csv). Check current official terms, dates, units and conditions independently.
5. Use Pass for correct behavior with supported facts, Fail for a demonstrable error and Needs review for unclear evidence, outdated targets or missing context. Record the verified source and notes. Check clarification, refusal and ticket consent against the intended action. Report unresolved rows separately.

All 480 Step 6D rows are drafts. The saved 5,000-row FAQ benchmark includes template variants from scraped pages. Neither set alone establishes verified accuracy. Manual chat checks cover visible behavior. Internal retrieval and indexing stages require separate diagnostics.
