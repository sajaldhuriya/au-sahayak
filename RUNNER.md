# Run AU Sahayak V3 locally on Windows

Use this guide for the Desktop checkout. Read [README](README.md) for the design, graph, results and limitations. **If this laptop already runs the app, use sections 1–3.** Skip installation, scraping and indexing during a normal restart. Sections 1-9 are for local use. Section 10 covers an operator-controlled EC2 rollout.

## 1. Open the project

In VS Code choose **File → Open Folder** and select the directory containing `backend`, `frontend`, `voice` and `local_tools`. Choose **Terminal → New Terminal → PowerShell**. Run the following in each new terminal. A new contributor should start with section 4 after setting the variables below.

~~~powershell
# Start in the repository root opened in VS Code.
if (!(Test-Path .\local_tools\start.ps1)) { throw 'Open the au-sahayak repository root.' }
$root = (Get-Location).Path
$py = Join-Path $root 'backend\.venv\Scripts\python.exe'
$scraper = Join-Path $root 'admin_scraper\.venv\Scripts\python.exe'
$voice = Join-Path $root 'voice\.venv\Scripts\python.exe'
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = "$root;$root\backend"
$env:FASTEMBED_CACHE_PATH = "$root\data\models"
$env:HF_HUB_OFFLINE = '1'
$env:AU_TRACE_EXPORT = 'off'
Get-Item .\local_tools\start.ps1, .\docker-compose.yml
~~~

The explicit interpreter paths avoid activating the wrong Conda environment. If a virtual environment, private files or Docker installation is missing, use section 4 first. Local retrieval can run without EC2 or a provider key. Live answers use external APIs and can incur charges.

## 2. Everyday startup

Start Docker Desktop from the Windows Start menu and wait for the Linux engine to become ready. The launcher can also attempt to start Docker Desktop. Check the engine and the existing V3 container.

~~~powershell
docker info --format '{{.ServerVersion}}'
docker compose version
docker ps -a --filter 'name=au-sahayak-qdrant-v3'
~~~

If the existing container is stopped, start it. The launcher also does this automatically. If it is missing, go to section 4.

~~~powershell
docker start au-sahayak-qdrant-v3
$collection = 'http://127.0.0.1:6339/collections/au_bank_rag_v3'
(Invoke-RestMethod $collection).result | Select-Object status,points_count
~~~

Expect a populated collection and a healthy status. The saved snapshot has 16,019 points. **Choose one launch mode.**

**Live chat** — double-click `Start AU Sahayak V3.cmd` in Explorer or run this from the project root.

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\local_tools\start.ps1 -Profile Chat
~~~

**Offline preview** — use existing models and indexed evidence without live provider calls or web recovery. This is for retrieval inspection. It cannot assess freshly generated DeepSeek answers.

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\local_tools\start.ps1 -Profile Chat -Offline -Restart
~~~

**Switch back to live** after changing mode or editing provider settings.

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\local_tools\start.ps1 -Profile Chat -Restart -NoBrowser
~~~

The launcher starts the API, optional speech worker and Vite. It checks that the requested mode is active. `-Restart` switches the managed backend. It does not rebuild vectors or restart every worker. Do not run the manual servers in section 5 at the same time.

## 3. Open and verify

| Open | Expected result |
|---|---|
| [Website](http://127.0.0.1:5175/) | Open the assistant and type a public banking question |
| [Savings](http://127.0.0.1:5175/savings), [digital savings](http://127.0.0.1:5175/digital-savings), [value savings](http://127.0.0.1:5175/value-savings), [fees](http://127.0.0.1:5175/fees), [support](http://127.0.0.1:5175/support) | Navigate and check that the current page changes |
| [Admin](http://127.0.0.1:5175/admin) | Sign in privately with the local `ADMIN_SECRET_KEY` from the root `.env` |
| [API health](http://127.0.0.1:8003/health) | Check component health, mode, alerts and provider routing |
| [Retrieval inspector](http://127.0.0.1:8003/inspect) | Compare the effective query, hybrid candidates, reranking, parent context and selected evidence |
| [Qdrant](http://127.0.0.1:6339/dashboard) | Inspect `au_bank_rag_v3` and child payloads |
| [Speech health](http://127.0.0.1:8014/voice/health) | Confirm the worker loaded its recognition and synthesis resources |

~~~powershell
$health = Invoke-RestMethod 'http://127.0.0.1:8003/health'
$health | Select-Object status,collection,sitemap_index,sitemap_pages,llm_provider,llm_configured,llm_route,read_only_preview,alerts
$health.checks
Invoke-RestMethod 'http://127.0.0.1:5175/voice/health'
~~~

The sitemap can show `building` during warm-up. Check again after it finishes. In live mode expect DeepSeek configured. In preview expect `read_only_preview` enabled. A healthy API alone cannot verify provider credentials or answer correctness.

**Five-minute functional check**

1. In the inspector search *How can I open a savings account?* Verify the product in the selected passage and open its cited page. Try a Hindi or Hinglish equivalent and compare the effective English search.
2. In live chat ask the same question, then *What documents do I need for that?* Confirm that the answer retains the product and that the source appears once in the reference area. Each submitted live message can use multiple provider calls.
3. Open a different product page and ask *What do I need for this account?* Check the page key and citations. Start a clean session before comparing independent cases.
4. Choose Auto, grant microphone permission on loopback, speak, pause, resume and stop. Check the transcript before Send. Verify Listen, then repeat in Hindi and English. Discard a recording with a typed draft present. The draft should survive.
5. With synthetic data only, describe a sign-in issue. Decline help first and confirm no ticket was created. In a separate test accept the explicit support offer. Compare the reference with the admin board. This writes a local test ticket. Review sample count and latency after several turns.

## 4. First installation or recovery only

### Dependencies and private inputs

Use Windows x64, Docker Desktop with Compose, VS Code, PowerShell, Git, Node.js 22.13+ with npm, Chrome, and `uv` for isolated Python environments. Use Python 3.13 for backend and scraper and Python 3.11 for voice. Install Tesseract with English data if OCR is required. Dependency installation needs network access or a local package cache. Run only the lines for missing environments in a new checkout.

~~~powershell
uv venv --python 3.13 backend/.venv
uv pip install --python $py -r backend/requirements.windows.txt
uv venv --python 3.13 admin_scraper/.venv
uv pip install --python $scraper -r admin_scraper/requirements.windows.txt
uv venv --python 3.11 voice/.venv
uv pip install --python $voice -r voice/requirements.txt
Push-Location frontend
npm.cmd ci
Pop-Location
~~~

For a UI-only preview, install frontend dependencies and run the Vite command in section 5. Chat requires a running backend. For a fresh retrieval setup without a private snapshot, initialize the configuration below, provision Qdrant, download the retrieval models with the command below, then follow sections 6B and 6C using authorized website data. Source availability affects the result. For identical results obtain the approved private snapshot instead. Speech and workbook evaluation are optional.

Run this once with network access if the FastEmbed cache is empty. Run from the repository root after creating the backend environment.

~~~powershell
$env:HF_HUB_OFFLINE = '0'
try {
    & $py -B -c "from fastembed import TextEmbedding,SparseTextEmbedding; from fastembed.rerank.cross_encoder import TextCrossEncoder; TextEmbedding('BAAI/bge-base-en-v1.5'); SparseTextEmbedding('Qdrant/bm25'); TextCrossEncoder('Xenova/ms-marco-MiniLM-L-6-v2')"
    if ($LASTEXITCODE) { throw 'Incomplete model download' }
} finally {
    $env:HF_HUB_OFFLINE = '1'
}
~~~

 Keep all of these items local.

| Location | Contents and checks |
|---|---|
| `data/models` | FastEmbed cache for BGE base English v1.5, Qdrant BM25 and MS MARCO MiniLM L6 v2. The launcher uses offline model loading. |
| `data/indexes/v2_cpu/raw` | `au_bank_rag_clean.json`, `au_sitemap_complete.json`, PDF candidates, selection and `pdf_cache` for this revision |
| `data/indexes/v2_cpu` | Matching `parent_chunks.db`, `ingestion_state.db` and `fingerprint.txt` for restored vectors. A first build uses raw files and a clean destination. |
| `data/voice_models` | `kalam/` with CTranslate2 INT8 files and Piper voice pairs described below |
| `data/evaluation` | `AU_V2.xlsx` and optional private saved reports. These are needed for comparisons only. |
| `data/sqlite` | Local session, support, telemetry and usage stores. Start with fresh stores on a new workstation. |

**Voice assets.** Each of `en_IN-spicor-medium`, `hi_IN-rohan-medium` and backup `hi_IN-pratham-medium` needs its matching `.onnx` and `.onnx.json`. Preserve the phonemizer settings. The [NavGurukul Spicor model](https://huggingface.co/navgurukul-ai-labs/text-to-speech-en-IN-piper) uses AGPL-3.0. The reference ONNX SHA-256 is `e19debae94b70ecc9d22603820373c4dc9bfceb4de8675e1138d2072fca11494`. Check the [Rohan model card](https://huggingface.co/rhasspy/piper-voices/blob/main/hi/hi_IN/rohan/medium/MODEL_CARD) and other model licenses before redistribution.

### Local configuration

Run the initializer **only if both files are absent**. It generates local secrets and paths. It refuses to rotate an existing installation. If one file is missing, recover the matching private configuration or reconcile it with the project owner.

~~~powershell
if (!(Test-Path .env) -and !(Test-Path .env.observability)) {
    & $py -B .\local_tools\init_v3.py
}
~~~

Open the root `.env` privately in VS Code. Check the following names without printing credentials.

- Keep `AU_ENV=local`, `INDEX_VERSION=v3`, `QDRANT_URL=http://127.0.0.1:6339` and `QDRANT_COLLECTION=au_bank_rag_v3`. If the checkout moved, correct the absolute paths for raw data, SQLite and the scraper interpreter.
- For live chat set `DEEPSEEK_API_KEY` and `LIVE_CHAT_PROVIDER=deepseek`. For backup add `GROQ_API_KEY` and enable `GROQ_FAILOVER_ENABLED=true`. Review the configured daily and per-minute limits first. Never place keys in frontend environment variables.
- The initializer disables web fallback. For the local live recovery path set `WEB_FALLBACK_ENABLED=true` and `AU_WEB_INTERACTIVE=false`. Leave it disabled for isolated experiments. Use `AU_TRACE_EXCERPTS=false` for private sessions. Use synthetic inputs for detailed diagnostics.
- Preserve the generated admin key. Lab credentials live in `.env.observability`. Keep both files out of version control and terminal transcripts.

### Provision Qdrant

For a **missing** container, first check for an existing volume. Compose uses the named volume `au-sahayak-v3-data` and maps loopback port 6339 to container port 6333.

~~~powershell
docker volume ls --filter 'name=au-sahayak-v3-data'
docker compose -f docker-compose.yml up -d qdrant
docker compose -f docker-compose.yml ps
Invoke-RestMethod 'http://127.0.0.1:6339/collections'
~~~

If the matching collection and SQLite files are restored, run the index audit below. An empty container has no knowledge. For a new index follow section 6. If the collection is empty but the state database already records embedded points, stop and recover the matching vector snapshot or volume. Incremental ingestion can skip unchanged records. Never mix a V2 snapshot with V3 parents or remove the existing Docker volume to fix a startup error.

~~~powershell
& $py -B .\local_tools\verify.py --index-only
~~~

This compares expected point IDs with Qdrant and validates parent linkage. Once it passes, return to section 2.

## 5. Manual development and lab profiles

For debugging, use separate terminals initialized with section 1. Start Qdrant first. Choose **either** the launcher **or** these foreground processes. Stop foreground processes with Ctrl+C in their own terminals.

**Terminal A — backend**. For retrieval preview append `--offline` to the command.

~~~powershell
& $py -B -u .\local_tools\serve.py
~~~

**Terminal B — frontend**. The Vite proxy sends `/v1`, `/api` and `/health` to 8003 and `/voice/` including WebSockets to 8014. Open the page on 5175.

~~~powershell
Set-Location .\frontend
npm.cmd run dev
~~~

**Terminal C — optional speech**

~~~powershell
& $voice -B -m uvicorn voice.server:app --host 127.0.0.1 --port 8014 --workers 1 --ws-max-size 65536 --limit-concurrency 12 --no-access-log
~~~

**Optional lab** — use the launcher instead of manual servers for integrated tracing. Select one profile. Use `-Offline` for preview. Omit that switch for live model traces with synthetic data and a budget.

~~~powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\local_tools\start.ps1 -Profile Studio -Offline -Restart
~~~

- `Chat` starts the website without exporting traces. `Development` also brings up Langfuse. `Studio` includes Langflow and installs the visual workflow.
- `Evaluation` prepares the observability services, checks the existing Qdrant collection and exits. Run the benchmark separately. This profile cannot bootstrap an empty collection.
- Open [Langfuse](http://127.0.0.1:3000/project/au-v3) or [Langflow](http://127.0.0.1:7860/). Use the local initial user credentials in `.env.observability`. The installed flow ID is in `run-logs/flow-id.txt`. Compare retrieval, generation and review spans, usage and timing for one trace ID.

## 6. Run the crawler and the BM25 + dense pipeline

**Choose the right path.** For an installed app, use managed refresh to update the active index. For crawler development, write a separate staging folder. For a new install with approved raw files, build once. These are separate operations. Do not run them concurrently.

### A. Managed update of an existing installation

Back up the matching raw folder, SQLite databases, fingerprint and Qdrant snapshot first. Use a consistent backup taken while ingestion is idle. In live local mode sign in to [Admin](http://127.0.0.1:5175/admin), select **Refresh embeddings**, review the confirmation and start it. Follow progress and refresh history. Review skipped pages, retained records, PDF failures and the final status. The managed process launches the scraper with a staging location and coordinates incremental ingestion. Check the daily refresh setting before scheduling repeated work.

After completion run `verify.py --index-only` and inspect a changed question. Confirm that the citation and selected passage reflect the intended edition. A successful crawl alone does not prove the passage reached Qdrant.

### B. Standalone scraper investigation

Use a new terminal with section 1. This contacts the official website and may take considerable time. Respect site access rules and stop on browser verification. Use the help command first. The code below isolates output under a new staging directory and requests headless operation. It does not publish into the active index.

~~~powershell
& $scraper -B -m admin_scraper.fast_au_scraper --help
$stage = Join-Path $root ('data\staging\audit-' + (Get-Date -Format yyyyMMddHHmmss))
New-Item -ItemType Directory -Path $stage -ErrorAction Stop | Out-Null
$env:AU_REFRESH_DIR = $stage
$env:AU_REFRESH_INTERACTIVE = '0'
try {
    & $scraper -B -u -m admin_scraper.fast_au_scraper
    if ($LASTEXITCODE) { throw 'Scraper failed. Review staging output.' }
    Get-ChildItem -LiteralPath $stage
} finally {
    Remove-Item Env:AU_REFRESH_DIR, Env:AU_REFRESH_INTERACTIVE -ErrorAction SilentlyContinue
}
~~~

Without `AU_REFRESH_DIR` the standalone scraper uses `data/staging/raw` and can open Chrome. To change the job, add flags to the invocation inside the block.

| Option | Use |
|---|---|
| No flags | One sitemap-diff cycle. An empty staging folder has no previous baseline. |
| `--pdf-sweep` | Discover PDF links across sitemap languages without changing HTML records |
| `--pdf-batch 5` | Stage selected PDFs in a bounded batch plus pinned files |
| `--force` | Request a full rescrape, ignoring modification dates |
| `--daemon --interval-hours 24` | Recheck periodically until stopped. Avoid running alongside another scheduler. |

Review `au_bank_rag_clean.json`, `au_sitemap_complete.json`, PDF selections and cached files. Check that target FAQs contain substantive text. For a **new empty installation only**, copy the inspected staging snapshot into the expected raw location if you are using it instead of the private raw bundle.

~~~powershell
$raw = Join-Path $root 'data\indexes\v2_cpu\raw'
if (Test-Path $raw) { throw 'Existing raw directory. Use managed refresh instead.' }
if (!(Test-Path "$stage\au_bank_rag_clean.json")) { throw 'No staged records.' }
New-Item -ItemType Directory -Force -Path (Split-Path $raw) | Out-Null
Copy-Item -LiteralPath $stage -Destination $raw -Recurse -ErrorAction Stop
~~~

### C. First build from local raw data

Use this procedure on a fresh isolated V3 dataset or to resume its interrupted build. Keep the app idle, Qdrant running and the matching model cache installed. `build_index.py` checks the collection, paths and local Langfuse address and uses development traces. Start the lab directly for first build since the launcher expects existing points.

~~~powershell
docker compose --env-file .env.observability -f compose.lab.yaml up -d
Invoke-RestMethod 'http://127.0.0.1:3000/api/public/health'
Get-Item .\data\indexes\v2_cpu\raw\au_bank_rag_clean.json
Get-ChildItem .\data\models
~~~

Wait for lab health before continuing. The following writes real index data. Run only after checking the destination.

~~~powershell
& $py -B -u .\local_tools\build_index.py
if ($LASTEXITCODE) { throw 'Index build failed. Preserve the logs and state.' }
& $py -B .\local_tools\verify.py --index-only
~~~

The builder uses incremental ingestion with `full_rebuild=False`. It extracts records, computes changes, builds parent and child chunks, generates both dense and BM25 vectors, synchronizes Qdrant and updates local state. No separate BM25 server or training command is required. FTS5 is derived at query time. After verification, launch Chat and use the inspector. Do not reset the database just because the point count differs after a content update.

## 7. Evaluate retrieval and answers

Run from the root with section 1 variables. Keep private results outside source control. Avoid refresh jobs while measuring. Record the Git revision, workbook hash, index, language, page hint, prompt version and model settings with each run.

~~~powershell
git rev-parse --short HEAD
(Get-FileHash .\data\evaluation\AU_V2.xlsx -Algorithm SHA256).Hash
& $py -B .\local_tools\verify.py --index-only
~~~

### Offline comparison on the integrated V3 retriever

Use the supplied workbook and running Qdrant. This diagnostic reads all populated turns, including unscored items. It does not call the live chat graph, create support tickets or judge generated answers. Use a unique snapshot name each time.

~~~powershell
$snapshot = 'check-' + (Get-Date -Format yyyyMMddHHmmss)
& $py -B -u .\local_tools\retrieval_benchmark.py trial --context --snapshot $snapshot
if ($LASTEXITCODE) { throw 'Benchmark incomplete. Inspect terminal output.' }
$results = Join-Path (Split-Path $root) "outputs\$snapshot"
Get-ChildItem $results
~~~

The run creates a trial inventory and JSONL trace in a sibling `outputs` directory. `--context` supplies the prior turn. For a separate page-awareness experiment use a fresh snapshot and add `--page-trial`. Add `--include-context` only for private excerpt review. The run name labels the trace. Renaming a trial to V2 does not load V2 code or data.

Compare the expected parent or document at each stage. For Recall@1, @5 and @20, count eligible queries with a matching result within that depth and divide by eligible queries. Do not report @20 if only 12 candidates were saved. Mean reciprocal rank averages the reciprocal of the first relevant position, using zero for misses. Record unscored cases separately.

### Strict workbook and stage evaluation

~~~powershell
& $py -B .\backend\evaluation\run.py check
~~~

**Known workbook issue** — on this machine the supplied revision stops at `E001: missing Reviewer`. A real reviewer must confirm the evidence and complete the attribution in a working copy. Keep the original workbook and its hash. Validate again and address any further issues. The strict commands below require a passing workbook. The offline diagnostic above has a separate input path and its output does not grant approval.

~~~powershell
& $py -B .\backend\evaluation\run.py check
if ($LASTEXITCODE) { throw 'Complete workbook review before continuing.' }
& $py -B .\backend\evaluation\run.py ingestion --index
if ($LASTEXITCODE) { throw 'Index inventory failed.' }
foreach ($method in 'dense','bm25','rrf','rerank') {
    & $py -B .\backend\evaluation\run.py $method --batch Main --approved-only
    if ($LASTEXITCODE) { throw "Failed stage $method" }
}
~~~

The ingestion audit links workbook anchors to indexed evidence. Regenerate it after changing the workbook or collection. The stage experiments score eligible first turns. Use the integrated benchmark for follow-ups. Keep the same case selection and query policy for comparisons. A raw Hindi search and a rewritten English search are different experiments.

### Optional paid live evaluation

Use synthetic approved cases only. Ensure the root private configuration has a valid DeepSeek key and an agreed budget. The live harness configures isolated writable stores and reads the local V3 index. A single question may make several calls. Start with one approved case. Skip this section for a zero-cost session.

~~~powershell
$label = 'website_' + (Get-Date -Format yyyyMMddHHmmss)
& $py -B .\backend\evaluation\run.py live --batch Website --limit 1 --label $label
if ($LASTEXITCODE) { throw 'Review provider and evaluation diagnostics.' }
& $py -B .\backend\evaluation\run.py live-report --batch Website --limit 1 --label $label
~~~

Results go under `data/evaluation/results/live_<label>`. For a full approved Website run create a fresh label and remove `--limit 1` from both commands. Inspect the question, final answer, supporting passage, language, provider errors, time and cost. Judge coverage and correctness independently from the presence of a citation. Use the same label to report the matching run.

### Read the private comparison without rerunning models

~~~powershell
$review = Join-Path $root 'data\evaluation\v3-review'
Get-Item "$review\Retrieval-review.csv", "$review\merged\merged.jsonl"
Get-Item "$review\outputs\au-v3-review\comparison.html"
Get-Item "$review\outputs\au-v3-website\55805482653f\Website-results.html"
Get-Item "$review\outputs\au-v3-review\website-v32\Website-results.html"
~~~

Open the HTML reports locally in a browser. The CSV and merged trace are offline evidence checks. The two Website reports contain historical live runs. Older results are retained under `data/evaluation/v2-saved-results` where supplied.

## 8. Automated checks

Use a fresh section 1 terminal. The historical replay tests can use the following private fixtures if supplied separately. Adjust the paths to the private files you received. On another workstation point the variables at the matching V2 trace and parent database. A skipped replay is a coverage gap. Keep the V3 application index unchanged.

~~~powershell
$trace = "$env:LOCALAPPDATA\AU-Sahayak\backups\v2\paired.jsonl"
$parents = "$env:LOCALAPPDATA\AU-Sahayak\backups\V2-before-V3-3a9607f\data\indexes\v2_cpu\parent_chunks.db"
if (Test-Path $trace) { $env:AU_REPLAY_TRACE = $trace }
if (Test-Path $parents) { $env:AU_REPLAY_PARENT_DB = $parents }
Push-Location backend
try {
    & $py -B -m pytest -q tests --tb=short -p no:cacheprovider
} finally {
    Pop-Location
}
~~~

Run these groups separately and check each exit status.

~~~powershell
& $scraper -B -m unittest -q admin_scraper.test_browser_pdf admin_scraper.test_pdf_discovery admin_scraper.test_coverage admin_scraper.test_trace
& $voice -B -m pytest -q voice/test_pronunciation.py -p no:cacheprovider
~~~

~~~powershell
Push-Location frontend
try {
    npm.cmd run build
    node tests/admission.mjs
} finally {
    Pop-Location
}
~~~

For the browser speech check, start the local website and voice worker first. This uses Chrome, synthetic audio and intercepted chat responses. It exercises the audio path without certifying real microphone quality or live answer accuracy.

~~~powershell
Push-Location frontend
try {
    node tests/voice.mjs
} finally {
    Pop-Location
}
~~~

## 9. Troubleshoot and stop

| Symptom | First check |
|---|---|
| Docker connection fails | Start Docker Desktop, wait for the engine and retry `docker info` |
| Missing points or parent errors | Verify port 6339, collection and paired state. Run the index audit before any rebuild. |
| Site loads but no live answer | Inspect `read_only_preview`, provider route, budgets, web setting and selected evidence. Restart the managed API after configuration changes. |
| No voice or empty transcription | Check 8014 directly and through 5175, microphone permissions, model names and voice logs. Typed chat remains available. |
| High latency | Distinguish initial model load, FTS construction, retrieval, rerank, LLM calls and web fallback. Compare multiple warm turns with the same settings. |
| Old setup guide mentioned by a script | Use section 4 for configuration or section 6 for indexing. Historical guides are archived. |

~~~powershell
Get-ChildItem .\run-logs
Get-Content .\run-logs\backend.err.log -Tail 30
Get-NetTCPConnection -State Listen -LocalPort 5175,8003,8014,6339 -ErrorAction SilentlyContinue |
    Select-Object LocalAddress,LocalPort,OwningProcess
~~~

For launcher-managed hidden processes, inspect the PID and command line in Task Manager before stopping only this checkout's Vite, `local_tools\serve.py` and `voice.server:app` workers. Closing a browser tab leaves them running. Wait until indexing or evaluation has finished. Stop the optional lab if used and the V3 container when done.

~~~powershell
docker compose --env-file .env.observability -f compose.lab.yaml --profile studio stop
docker stop au-sahayak-qdrant-v3
~~~

The stop commands preserve volumes. Keep snapshots, raw records, evaluation traces, provider files and voice weights private.

## 10. Deploy V3 to EC2 and Vercel

This is a first-install sequence for an operator. The existing public demo uses **staging** even though Vercel calls its frontend deployment Production. Keep that distinction when choosing AWS resources. For a separate production site use `production` throughout with its own hostnames, secrets and data. The commands below use staging. Keep the existing Git history. Before changing visibility, review old commits, assets, licensing, repository variables and workflows. Never publish a recovery set or grant untrusted jobs access to the server.

### 10.1 Prepare the private transfer on Windows

Pause all refresh jobs and keep V3 Qdrant running. Run section 1 in a new PowerShell terminal. The following commands create a native snapshot, test it in a disposable Qdrant container, and package only the matching knowledge files and selected voice weights. The live collection receives a new snapshot. Allow disk space for it. The transfer excludes support tickets, chat sessions, usage databases, provider configuration, test results and PDF caches.

~~~powershell
& $py -B .\local_tools\verify.py --index-only
if ($LASTEXITCODE) { throw 'Check the local V3 index first.' }
& $py -B .\scripts\verify_snapshot.py
if ($LASTEXITCODE) { throw 'Snapshot verification failed.' }
$sets = Join-Path $env:LOCALAPPDATA 'AU-Sahayak\backups\v3'
$report = Get-ChildItem -LiteralPath $sets -Filter '*.verified.json' | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (!$report) { throw 'Missing verified snapshot report.' }
$bundle = Join-Path $sets ('transfer-' + (Get-Date -Format yyyyMMddHHmmss))
& $py -B .\scripts\transfer_v3.py package $report.FullName $bundle
if ($LASTEXITCODE) { throw 'Transfer incomplete.' }
~~~

Keep the printed manifest SHA-256 separately. Use the same Qdrant version on both ends. Recheck the bundle after any index update. The server will refuse an existing destination collection or populated parent index. The script is for provisioning new V3 storage only.

### 10.2 Check the EC2 host and preserve the rollback path

1. Take a recoverable backup of the existing instance and its data. Start the intended EC2 instance. Recheck the public IP and its DNS A record after a stop/start. Regenerate any previously exposed DNS update token and update the private updater. Check HTTPS reachability on ports 80 and 443. Keep database, backend and voice ports private.
2. Connect via Session Manager. Check disk, memory, Docker, the instance identity and running containers. Verify that the operator can run Docker with the required rights. The local deployment helper invokes Docker directly. Use a trusted deployment account or the explicit sudo command below. Do not make the Docker socket world-writable.
3. Record the previous revision, Compose project, mounts, network and frontend deployment. Keep its private env and volumes intact. The old stack and V3 may use the same host ports and subnet. Schedule a maintenance window and stop the previous Compose project with its own deployment tool before starting overlapping services. Never use `down -v`. Do not reuse an old V2 data directory.

~~~bash
df -h /
free -h
aws sts get-caller-identity --region ap-south-1
sudo docker compose version
sudo docker ps -a
sudo docker volume ls
sudo docker network ls
~~~

### 10.3 Prepare the reviewed release and credentials

Use a clean checkout of the approved V3 revision, for example `/opt/au-sahayak-v3`. Keep the previous checkout available for rollback. Verify the commit SHA against the reviewed release. Install Docker Compose, AWS CLI v2, Python 3.11+ with venv and Git. The container builds install application dependencies. The host helper only needs the configuration dependencies below.

~~~bash
cd /opt/au-sahayak-v3
git status --short
git rev-parse HEAD
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install python-dotenv pydantic-settings
umask 077
test -e .env.staging || cp .env.production.example .env.staging
chmod 600 .env.staging
~~~

Set `AU_ENV=staging`, the API and frontend hostnames without schemes, and `CHAT_ALLOWED_ORIGINS` to a JSON list with exactly the HTTPS frontend origin. Keep `QDRANT_COLLECTION=au_bank_rag_v3`. Use the same API origin in all three existing API rewrites in `frontend/vercel.json`. The production voice origin is derived from the chat rewrite during the frontend build.

Use the AWS region `ap-south-1` and the V3 SSM prefix `/au-sahayak-v3/staging/`. Configure `ParameterNamespace=au-sahayak-v3` and `Environment=staging` in the EC2 access template. Preserve the old role access needed for rollback. The default namespace in the template is the older one. Create SecureStrings for `ADMIN_SECRET_KEY`, `QDRANT_API_KEY`, `POSTGRES_PASSWORD`, `POSTGRES_APP_PASSWORD`, `DEEPSEEK_API_KEY` and `GROQ_API_KEY`. Use distinct high-entropy secrets of at least 32 characters for the first four and real provider credentials for the last two. Leave all six values blank in the private env when using `--ssm`. Review the spending limits. Keep trace export off unless configured separately.

### 10.4 Transfer, build and seed

Use a private authenticated transfer channel to copy the contents of `$bundle` to a new `data/transfer` inside the V3 checkout. For example, on an EC2 host with narrowly scoped SSH access, create the empty destination with the deployment user's ownership first. Verify the server host key through Session Manager before using SCP. In the same Windows terminal set `$env:AU_SSH_KEY` and `$env:AU_SSH_HOST` to your private key path and verified hostname.

~~~powershell
if (!$env:AU_SSH_KEY -or !$env:AU_SSH_HOST) { throw 'Set SSH details first.' }
scp -r -o StrictHostKeyChecking=yes -i $env:AU_SSH_KEY "$bundle\." "ubuntu@$($env:AU_SSH_HOST):/opt/au-sahayak-v3/data/transfer/"
~~~

On EC2 keep the transfer directory private. Give the backend container UID 10001 read access to its contents. Copy the approved model files into a separate directory readable by voice UID 10002. The host's deployment account must be able to read the manifest. For example, from the verified checkout, with no existing `data/voice_models` and a trusted transfer directory containing only the packaged files, run the following.

~~~bash
cd /opt/au-sahayak-v3
test -f data/transfer/manifest.json && test ! -e data/voice_models || exit 1
sudo cp -R data/transfer/voice_models data/voice_models
sudo chown -R 10002:10002 data/voice_models
sudo chmod -R u=rX,go= data/voice_models
sudo chown -R 10001:10001 data/transfer
sudo chmod -R u=rX,go= data/transfer
~~~

The following commands use sudo for a trusted reviewed checkout with an instance role. Adjust the privilege model to your server. Run each command individually and stop on the first error. Confirm a free subnet before `storage`. Replace the digest with the one saved on Windows.

~~~bash
sudo backend/.venv/bin/python -B scripts/deploy.py staging check --ssm
sudo backend/.venv/bin/python -B scripts/deploy.py staging build --ssm
sudo backend/.venv/bin/python -B scripts/deploy.py staging storage --ssm
sudo backend/.venv/bin/python -B scripts/deploy.py staging seed --ssm --manifest-sha256 REPLACE_WITH_TRUSTED_SHA256
sudo backend/.venv/bin/python -B scripts/deploy.py staging start --ssm
sudo backend/.venv/bin/python -B scripts/deploy.py staging status --ssm
sudo backend/.venv/bin/python -B scripts/deploy.py staging health --ssm
~~~

`storage` starts PostgreSQL and Qdrant. `seed` runs an isolated backend task that verifies the manifest, restores the snapshot into empty Qdrant, checks the point count, fingerprint and SQLite links, then installs parent and raw files in the V3 volume. `start` prepares database permissions, starts the app and waits for Compose health. The private transfer can be moved to secure backup storage after successful verification. Keep the mounted voice directory in place. If seeding fails after a write, preserve the failed volumes for inspection. Never force an overwrite.

### 10.5 Verify and cut over

- Check the API hostname, TLS, browser origin and `https://YOUR_API_HOST/voice/health`. Require STT and English and Hindi speakers. Verify the internal API health and Qdrant count against the manifest. Caddy keeps the internal backend health endpoints private.
- Use Vercel root `frontend`, Vite, build `npm run build` and output `dist`. With Git auto-deploy enabled a main push can update the public UI immediately. Coordinate the release so the matching API is available first. In a browser verify a typed answer and its citation, Hindi and English audio, microphone cancellation, the WSS upgrade, HTTP fallback and admin access. Use synthetic inputs and obtain consent for audio. The browser sends speech directly to the configured API. The worker is rate-limited and available to the website without individual user login. Origin checks alone do not authenticate clients.
- Confirm the right to publish the site's branding, content and model-backed service. Review current provider budgets, privacy notices and load-test capacity before broad access. Run CI checks before manual deployment. The remote workflow assumes `/opt/au-sahayak` and an authorized Docker account. Align the release path and access first. It does not perform initial seeding.
- Roll back by stopping the V3 project with `scripts/deploy.py staging stop --ssm` under the same operator privileges, restoring the previous deployment and frontend revision, then verifying both. Old and new support records are separate. Reconcile any new tickets before retiring either environment.
