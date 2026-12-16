# AU Sahayak V2 evaluation

Use `backend/evaluation/` for new evaluation code. Store all new datasets, evidence and run results in `data/evaluation/`. Version approved datasets there.

## Run the evaluation

Use PowerShell from the project root with the existing backend environment. See [plan.md](plan.md) for the scoring protocol. Save Excel before checking. The runner only reads data/evaluation/AU_V2.xlsx and never edits the workbook.

### 1. Check the team's work offline

```powershell
$python = '.\backend\.venv\Scripts\python.exe'
$runner = '.\backend\evaluation\run.py'
& $python $runner check
& $python $runner audit
```

- **Cases** uses one row per turn. Keep row 4 headers and the original sheet names. Use literal values. Enter Pending, Hold or Approved and record a reviewer. A single unapproved turn holds back the conversation. For each factual turn also approve its linked Evidence rows with reviewer and checked date. Separate multiple IDs with commas. Each evidence row belongs to one case and turn.
- **Website** is independent. Fill in the question, language (en, hi or hinglish), official HTTPS URL, section or page number, evidence, expected answer, check date and author. A second person fills Reviewer and sets Approved. No duplicate entry in Cases or Evidence is needed. Only empty Pending slots are ignored. This batch tests standalone factual questions from the home page. Keep it unseen until the final comparison. Check for overlap manually.
- **Audit** checks the local HTML excerpt against its record ID and URL and the PDF file against the manifest and SHA-256. Review PDF text, dates and table conditions separately. Investigate mismatches before running. Website rows stay independent of this snapshot.

### 2. Replay only after review

Start the local V2 backend using [RUNNER.md](../../RUNNER.md). Confirm the test environment has isolated session, ticket and cache storage. Live runs can write normal app records, generate traces, use configured web fallback and incur provider charges. The runner checks the V2 collection and requires live tickets disabled. It sends text only and never clicks a ticket button.

```powershell
# Replace with the actual configuration for this experiment.
$label = 'revision / model / prompt / index snapshot / cache mode / web mode'
& $python $runner run --batch Pilot --limit 1 --label $label
# Later, select one of these when ready. A new run starts fresh sessions.
& $python $runner run --batch Pilot --limit 30 --label $label
& $python $runner run --batch Main --limit 170 --label $label
& $python $runner run --batch Website --limit 30 --label $label
```

Use --case C015 within Pilot for one specific conversation. The limit counts conversations and a follow-up costs another turn. Runs start at the first eligible ID each time. Never send private customer data. Only language, page and message go into chat. The CSV in data/evaluation includes hidden expectations, actual answers, timing, cache flag, citations, trace fields returned by the API and a workbook hash. Keep it private.

### 3. Review actual answers and score

Open the printed review CSV in Excel. Preserve all rows and headers. Check action, language, facts, evidence support, missing conditions and forbidden behavior. Use the case and turn IDs to consult the workbook. Record Pass or Fail in verdict and use notes for reasoning. Leave uncertain outcomes Pending and keep Error rows. Enter the earliest evidenced stage in first_failure, for example rewrite, retrieval, writer, safety, web, provider or unknown. Inspect Logfire if needed. Save as UTF-8 comma-separated CSV.

```powershell
$results = Get-ChildItem .\data\evaluation\review_*.csv | Sort-Object Name -Descending | Select-Object -First 1
& $python $runner report --results $results.FullName
```

A conversation passes only if all its turns pass. Errors count against success. Language match compares the API language tag. URL match compares cited source links, ignoring fragments and trailing slashes. Neither establishes factual correctness. Server latency excludes client polling. The runner does not have raw ranked candidates, so Recall@5 and reranker scores need separate instrumentation. Optional experiment export is available below. Online sampling remains future work.



### 4. Measure ingestion and chunk coverage

From the repository root (same PowerShell variables as section 1), run one command at a time.

```powershell
& $python $runner ingestion
& $python $runner ingestion --index
& $python $runner ingestion --index --approved-only
```

Use a stable snapshot outside refresh windows. The default run reads local HTML, re-extracts the selected PDFs with the app extractor, and checks the V2 parent and ingestion-state databases in read-only mode. The index option adds a read-only scan of the local au_bank_rag_v2 collection on port 6337. It reads IDs, payloads and dense and sparse vectors in batches without saving vectors. See [RUNNER.md, section 8](../../RUNNER.md) for the 12 metrics and independent reference requirements. Reports go to data/evaluation/results/ingestion_<UTC>.json. A missing index measurement is null. No LLM is used.

**Anchors.** A short exact quotation from an official passage acts as an anchor. By default each Local excerpt on Evidence or Evidence on Website supplies one. To override it, append an optional Anchors column in row 4 of either tab. Paste literal source text in the source language. Separate independently required spans with two vertical bars, for example "eligibility clause || exception clause" using the real text in place of these labels. Keep units and qualifiers with the relevant number. Use Page 1 or another exact PDF page in the locator. Add separate evidence rows for different pages. Never rewrite a reference to make the score rise. Keep drafts Pending until independently verified.

**Scoring.** Each metric uses its own denominator. Inspect collection_metrics for all records and cohorts for separate diagnostic and approved scores. The eight evidence checks include conditional retention, boundary loss and end-to-end coverage. Edit distance and numerical accuracy use approved independent transcripts only. See RUNNER.md section 8.

Use the format breakdown and the first failure for each anchor. Corroborate PDF table relationships visually. HTML excerpts derived from the cleaned corpus are consistency checks. Independent Website evidence tests missing coverage. Source matches cannot measure the whole site's extraction accuracy, embedding quality or search relevance. The inventory also reports records without point IDs, which can include deliberately filtered stubs.

### 5. Optional Langfuse experiment tracking

In Langfuse project settings create project API keys. Put these settings in the repository root .env locally. Use the correct project region, for example https://cloud.langfuse.com or https://us.cloud.langfuse.com. Keep keys out of version control.

```dotenv
LANGFUSE_BASE_URL=
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
```

```powershell
& $python $runner ingestion --index --approved-only --langfuse
& $python $runner report --results $results.FullName --langfuse
```

Only the explicit flag exports. Omitting --approved-only includes diagnostic anchors under distinct score names. The local report is saved first. Open Experiments in Langfuse to compare runs. This uses [native OpenTelemetry experiments](https://langfuse.com/integrations/native/opentelemetry/experiments) and the scores API alongside existing Logfire. Inputs include anonymous item IDs, workbook hash and applicable format and review cohort. Outputs contain numeric results. No question, answer, excerpt, source URL, or reviewer name is sent. The separate au-v2-ingestion-summary experiment records each measured metric with its denominator. Each anchor or chat item has one primary score (indexed coverage, parent coverage without --index, reviewed turn success or technical error). Experiment spans represent uploaded results. Use recorded latency for timing. Retries resume from local receipts under data/evaluation/results/.uploads. Keep this ignored directory when cleaning results. Repeating the same workbook and numeric outcomes with the same project key skips confirmed items, even when the run timestamp or row order changes. After an interrupted score write, the runner checks Langfuse before retrying. If score reads are denied, resolve access before resuming. Changing keys or deleting receipts loses local history.

## V2 team plan

**Workbook checks, source audit, replay and human scoring implemented.** Langfuse experiment tracking is opt-in. Live monitoring requires separate privacy review. No V2 accuracy claim has been established.

| Order | Team work | Evidence to record |
| --- | --- | --- |
| 1 | Review a 30-scenario pilot across HTML, PDF tables, follow-ups, ambiguous requests, safety and support. Include English, Hindi and Hinglish. | Dated AU sources, required claims and conditions, acceptable actions and forbidden conclusions. Keep related turns and translations together. |
| 2 | Link one reviewed scenario library to source evidence. Derive role-specific inputs and keep technical fixtures separate. Reserve fresh families for the holdout. | Case IDs, input, hidden expected output, risk, reviewer, split and dataset version. Never submit labels to the normal chatbot. |
| 3 | Freeze the code, prompt, model, cache mode and index snapshot. Check extraction and indexed evidence before judging answers. | First missing evidence stage. Compare BM25, dense, RRF and reranking on identical queries. Report Recall@5, first relevant rank and final context coverage. |
| 4 | With approved model access, compare real rewrites with reviewer queries. Test the writer on fixed evidence and the verifier on known good and bad drafts. | Lost constraints, unsupported claims, correct drafts rejected and incorrect drafts accepted. Calibrate any external judge against human decisions. |
| 5 | Replay isolated sessions with safety, memory, language, web fallback, ticket consent, cache and refresh cases. | Task success, critical failures, p50/p95 latency, tokens and cost. Separate provider outages from quality failures. |
| 6 | Compare one change at a time on matched cases and confirm on a fresh holdout. | Paired wins, losses, regressions and a release decision. Recheck every confirmed privacy, consent or material financial error. |
| 7 | Start online monitoring with metadata only. Add sanitized sampled review only after privacy and budget approval. | Review recurring misses, reconstruct safe examples and add reviewed cases to the regression set. |

The 480 multilingual prompts are drafts. The legacy 5,000 FAQ rows share source passages. Keep case data private until reviewed. Use an isolated database for tickets and updates. No one needs to run every legacy stage to contribute.
