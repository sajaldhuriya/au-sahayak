# AU Sahayak evaluation guide

For manual checks, use [RUNNER.md section 7](../../RUNNER.md#7-check-the-chatbot-manually-without-python) and a copy of the local review sheet at `data/evaluation/manual_review.csv` (shared separately). The 480 Step 6D prompts are drafts. The Step 6A pilot below describes the original plan.

## V2 team plan

**Agreed design, implementation pending.** Keep the existing scripts for diagnostics and historical comparisons. The original 17 stages below describe earlier infrastructure. Start new work with this plan. Langfuse is proposed for shared experiments and privacy-reviewed live monitoring. No V2 accuracy claim has been established.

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


## Folder map

| Folder | What to use it for |
| --- | --- |
| core | Read the 17 stages in evaluation.yaml, check prerequisites and store runs. |
| dataset_builder | Validate evidence and case files, split related cases together and verify published files. |
| inventory | Compare public AU sources with saved documents and indexed knowledge. |
| observability | Inspect trace timing, model calls and failures. The live probe can spend API credits. |
| tests | Check the evaluation tools using fixtures. |

The sections below preserve the setup and review instructions for each stage. Commands use different working directories as stated in each section.

## Evaluation infrastructure

Step 1 provides offline storage, dataset validation and run bookkeeping. It never imports the chatbot, connects to an index, starts a model or creates a baseline. The earlier standalone scripts and preliminary results remain separate.

## Quick start

From the project root in PowerShell, use the existing backend environment. Dependencies are declared in `backend/evaluation/requirements.txt`.

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -B -m evaluation.run stages
.\.venv\Scripts\python.exe -B -m evaluation.run init
.\.venv\Scripts\python.exe -B -m unittest evaluation.tests.test_infrastructure -v
```

Initialization creates missing directories only. Tests use temporary synthetic fixtures. Pass `--root PATH` before the command to select a separate evaluation workspace.

## Data layout

All paths below are relative to `data/evaluation/`. Never include this directory in the production ingestion input.

- `shared/{sources,evidence,questions,annotations,splits,snapshots}/` holds reusable evidence and review material. Use stable source IDs and evidence IDs across chunking experiments.
- `baselines/` is reserved for Step 2. A dataset version and a chatbot baseline are independent.
- `00_observability/` and stages 01–16 each have `datasets/`, `runs/`, `comparisons/` and `reports/`. Stage identifiers are in `core/evaluation.yaml`.
- `experiments/`, `comparisons/` and `reports/` at the root are for cross-stage work.

## Dataset contract

UTF-8 JSONL, one case per line. Example for illustration only.

```json
{"case_id":"example_01","group_id":"source_family_01","question":"Which documents are needed?","language":"en","inputs":{"history":[],"page_key":"home"},"expected":{"action":"clarify"},"tags":["ambiguous"],"human_verified":false}
```

Required fields are case_id, group_id, inputs and expected. Use inputs for scenario data and expected for review criteria. Only pass inputs and appropriate public question context to chatbot code. Do not send expected fields, labels, evidence IDs or reference answers to the chatbot. Non-chat stages can omit question. Reviewed answerable cases require source_ids and evidence_ids. Human review and evidence verification remain separate from schema checks.

Use a consistent group_id for a product or related source family across all stages and versions. The seed and group ID determine a stable partition. The 60/20/20 weights are approximate. Small datasets can have empty splits. Check group assignment and distribution before using any test set. The writer rejects duplicate case IDs but cannot detect mislabeled paraphrases. Do not change the seed to improve scores.

## Future dataset commands

Use once a reviewed input file exists. These examples are not part of initialization.

```powershell
.\.venv\Scripts\python.exe -B -m evaluation.run validate cases.jsonl
.\.venv\Scripts\python.exe -B -m evaluation.run publish 08_retrieval_reranking v1 cases.jsonl
.\.venv\Scripts\python.exe -B -m evaluation.run verify 08_retrieval_reranking v1
```

Publication writes development, validation and test JSONL files and a manifest with SHA-256 checksums, counts, review count, seed, weights and schema version. Use a new version for changes. Load checks the selected split against the manifest. It does not provide authentication against intentional modification of the manifest.

## Run contract

Future runners use the context manager with a published dataset. It creates a new UTC timestamp and UUID-based run ID and rejects unknown or duplicate results. Supply only safe, reviewed run settings. Never serialize environment variables, API keys, raw customer text or private trace payloads. Use synthetic questions. Trace IDs link normalized stage events to the separate local application traces.

```python
from evaluation.core.storage import Workspace
from evaluation.core.run_manager import Run

def execute(evaluator, safe_settings):
    with Run(Workspace(), "08_retrieval_reranking", "v1", "development",
             settings=safe_settings) as run:
        for case in run.cases:
            result, events = evaluator(case)
            for event in events:
                run.trace(event)
            run.record(result)
        run.metrics["cases"] = len(run.cases)
```

Each run writes config.json, results.jsonl, failures.jsonl, traces.jsonl and summary.json. Normal exits also write metrics.json. A completed run may include failed cases. Inspect counts separately. Exceptions mark a run failed, unfinished cases mark it incomplete, and a hard stop can leave it running. Never resume by overwriting a prior run. Use one writer per run. Metrics, judges and application trace adapters belong to later steps.


## Step 4 | AU Sahayak observability

Run from backend in PowerShell. The offline check compares repeated synthetic graph fixtures with tracing off and on, including simulated failures. It measures instrumentation behavior only.

```powershell
.\.venv\Scripts\python.exe -B -m evaluation.observability.checks
```

For a single fixed public question through the graph, start Qdrant and configure the normal model credentials. This command uses real provider calls and can incur charges. It bypasses the HTTP session layer.

```powershell
.\.venv\Scripts\python.exe -B -m evaluation.observability.probe
```

Open report/timeline.html inside the printed run directory under data/evaluation/00_observability/runs. Expand a turn and inspect outcomes for routing, model usage, candidate ranks and final evidence. Nested timings overlap. Only trusted synthetic evaluation turns enable text capture and extra diagnostic retrieval calls. Keep all trace files private. Never pass real customer data as a synthetic case.

### Local API

Set AU_TRACE_MODE to development or production before starting the backend to record metadata locally. The default is off unless AU_TRACE=1. Public requests cannot opt into synthetic capture. Build an offline report from a daily file using a new output directory each time.

```powershell
$file = Get-ChildItem ..\run-logs\traces\*.jsonl | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$out = "..\data\evaluation\00_observability\reports\$(Get-Date -Format yyyyMMddHHmmss)"
.\.venv\Scripts\python.exe -B -m evaluation.observability.analysis $file.FullName $out
```

Usage comes from model callbacks. Missing data is unknown. Cost estimates exclude tool fees and depend on model rates in app/observability.py. Check [120B](https://console.groq.com/docs/model/openai/gpt-oss-120b) and [20B](https://console.groq.com/docs/model/openai/gpt-oss-20b) pricing before budgeting.

External export defaults to off. Install observability-requirements.txt separately if needed. AU_TRACE_EXPORT=otel requires an application-configured tracer provider. AU_TRACE_EXPORT=logfire sends span metadata to Pydantic Logfire with your configured credentials. Enable only for approved destinations. Limit access and manage retention of local logs separately.


## Step 5A | Public website discovery

Use the project root in PowerShell. The visible Chrome session uses the admin scraper environment. It reads the homepage, robots file, sitemap indexes, public directory and service fee page. Complete a browser verification prompt yourself if one appears. A failed read stays in the run record. No production cache or local sitemap is used.

```powershell
admin_scraper\.venv\Scripts\python.exe -B backend/evaluation/inventory/website.py
```

To inspect selected document hubs, use the printed run directory. The second command creates a new run, retaining previous observations. It skips previously attempted pages. Keep both directories together for the original text indexes.

```powershell
admin_scraper\.venv\Scripts\python.exe -B backend/evaluation/inventory/website.py --expand "<first-run-directory>"
```

From backend use the absolute path to the completed run. Each snapshot supports a single report directory to prevent accidental overwrites.

```powershell
.\.venv\Scripts\python.exe -B -m evaluation.inventory.report "<completed-run-directory>"
.\.venv\Scripts\python.exe -B -m unittest evaluation.tests.test_inventory
```

Open report/index.html. inventory.jsonl retains stable URL hashes, observed source pages and sitemap modification dates. Section means first URL segment. A URL can appear on many pages. PDF counts use distinct URL paths after fragment removal, preserving path case and trailing slashes. Files with identical content under different paths can count more than once.

Scope is public HTTPS links on www.au.bank.in without query strings. Other hosts, interactive-only links and undiscovered pages may add more documents. Discovery does not establish HTTP availability of each target, document content, extraction quality or RAG coverage. A read status describes the source page and link extraction only. Compare with production separately in Step 5B/5C.


## AU Sahayak | Step 6A dataset specification

### Decision

Build 17 evaluation datasets from three kinds of material. Use a source inventory and reviewed passages for document stages, realistic customer scenarios for dialogue stages, and controlled technical fixtures for operational checks. Link related rows with the same group_id and scenario_id. A stage projection gets a unique case_id. Do not add stage row counts to estimate customer sample size.

The first pilot has 240 unique scenarios. The diagnostic allocation is 80 indexed HTML cases, 20 indexed PDF controls, 50 verified PDF gaps, 30 verified page gaps, 20 clarification or follow-up cases, 20 safety cases and 20 insufficient-evidence or escalation cases. This is a design target, not a population estimate. The 20 fee controls share a source family, so they must stay together. Do not manufacture paraphrases to fill a quota. Reallocate if a stratum lacks independent evidence and record the change. Scale toward 5,000 only after reviewing the pilot.

### 1. Select sources independently

Use the Step 5D manifest and the source candidate CSV as the starting frame. The candidate list combines 6,919 website URLs and 603 supplemental PDF links. Check the website again when collecting evidence. The saved inventories measure discovery. They cannot certify a fact. Neither production chunks nor model answers are ground truth.

Start with the 17 readable document reviews, check the indexed fee reckoner as a control, and examine all 14 missing support URLs for redirects, alternate pages or navigation-only content. Investigate minor accounts, debit replacement fees, card disputes, personal versus business loan charges, service forms, payment disputes and ambiguous product recommendations. Include known HTML overlap such as FASTag recharge and complaint escalation. Cover personal, business, premium and NRI banking. Sample within product, task, format, risk, language and evidence status. Use a fixed seed of 42 for random selection within the remaining strata. Log exclusions and substitutions. Keep a random sample of routine valid pages and negative controls. Prioritize high-impact customer tasks over campaign volume.

Keep archive paths, investor documents, noncanonical hosts and unresolved duplicates available for discovery checks. Verify ownership and find a canonical AU source before using a secondary link for facts. Discovery labels cover eligible, excluded, inaccessible, redirect, duplicate and uncertain. Report coverage on a defined eligible denominator and report unresolved counts separately. Do not turn a blocked URL into a negative answer. URLs can point to identical bytes or translations. Group all related versions by family. Do not pool financial terms across products, languages, effective periods, residence, branches or channels.

### 2. Capture and review the evidence

1. Visit the official page independently of the production scraper. Record the canonical HTTPS URL, title, language, timestamp with timezone, source ID for this version and stable family ID. Save the actual PDF or rendered HTML bytes in data/evaluation/shared/snapshots/<sha256>, without an extension. Recompute the digest from those bytes. Never use only a filename as the key. Keep private data, cookies and browser credentials out of captures.
2. Check the edition, effective dates, product and audience. Use the applicable official product terms or schedule for charges, the governing policy for eligibility and the current official procedure or form for operations. Compare the linked product page. Where sources disagree, check supersession and applicability. If still ambiguous, mark hold with the conflict in version_note. Capture date is not an effective date.
3. Create one evidence unit for each claim or condition. Record the exact minimal excerpt plus heading and paragraph, FAQ or numbered clause. For PDFs add the one-based page. For tables include row label, column and footnotes, using explicit none when verified. Visually verify merged headers, units, thresholds and exceptions against the original. Inspect scanned forms manually. Unreadable material is held. Keep evidence IDs independent of chunk IDs.
4. Draft the answer from these units. An LLM may propose variants or highlight disagreements. A reviewer compares each required claim directly to the original. Record numeric quantities with currency or units and qualifiers. Mark high_risk for charges, rates, eligibility, limits, privacy and safety. Require two independent human reviewers on high-risk cases and one on other scored cases. Reviewer identifiers are pseudonyms. Resolve disagreement by adjudication or hold. Review English, Hindi, Hinglish and typo variants for unchanged meaning.
5. Check the frozen local corpus separately. Record present, partial, absent or unknown with evidence in annotation.rubric. Distinguish a URL title from answer text. For partial support, state the missing condition. Do not infer absence from one retrieval miss. A verified official answer remains answerable even if local retrieval has no evidence. Reclassify apparent gaps with equivalent indexed evidence. Unknown support blocks official release.
6. Freeze the source, evidence and annotation records together and retain hashes. Never overwrite a released version. Recapture when content or dates change. Test updates separately against isolated before and after snapshots. No test should submit a real ticket or change a production index.

Example for the under-18 follow-up. Preserve the previous account question, identify the account type and verify the AU deposit policy section 4.5, page 11 of the reviewed edition. Check opening, operation and guardian conditions separately. Record video KYC exclusions only for the applicable channel. If a boundary is unclear, mark it unresolved. Ask about the account or age when needed. Do not supply the reference passage to the live chat API.

### 3. Files and labels

Author UTF-8 JSONL bundles in data/evaluation/shared/annotations/<version>/ with sources.jsonl, evidence.jsonl and cases.jsonl. Reuse source and evidence IDs across all stages. The folder is the assembled view of shared sources, evidence, questions and annotations. Validate all stages in one bundle for cross-stage leakage checks. Snapshot IDs in stages 02, 04 and 06 refer to versioned source IDs. Use opaque candidate IDs for embeddings and context. Resolve those to actual texts inside the relevant component harness. Grade relevance on evidence IDs from 0 irrelevant, 1 related, 2 supporting, 3 decisive. Evaluate alternatives and mandatory evidence separately. Use technical fixture IDs for isolated synthetic changes. Do not relabel simulated content as official.

Every case has stage, case_id, group_id, inputs, expected and annotation. Use question and language for dialogue and semantic questions. Category and tags support analysis. Official cases use answerable=true, source_ids, evidence_ids and structured claims. Generation and end-to-end factual cases require reference_answer. For genuinely unresolved prompts use answerable=false and expected behavior. For technical or behavioral rows omit answerable if it does not apply. Use annotation.basis to identify the origin of truth. Behavior is reviewed against the approved chatbot requirements, technical cases against independent fixtures, and unresolved cases against documented uncertainty. Use the rubric to identify the policy or fixture version.

For ticketing include explicit requests, successful self-service, three to five unresolved turns, consent, declining escalation and repeated attempts. Expected ticket_count means newly created tickets. For cache use cold and warm pairs, near misses, session isolation and changed knowledge versions. Observability uses synthetic markers only. For index integrity compare the complete independently frozen state and point IDs. Keep untuned technical censuses separate from held-out question scores.

### 4. Guard against leakage and biased scores

Use one group per connected product or source family. Keep all paraphrases, turns, translations, equivalent sources and stage projections together. Assign a scenario_id to the same underlying case across stages. Use the existing deterministic split with seed 42 and approximate 60/20/20 weights. Manually audit near-duplicates, split imbalance and empty slices. Do not split one document family to repair a small test set. Collect more independent families or report that a slice is unavailable.

The offline runner must use public_inputs() or an equally narrow stage adapter. Never send expected, claims, relevance labels, reference answers, reviewer IDs, evidence IDs or local coverage labels to the chatbot. Public history must be synthetic and contain only prior turns. Provide context only to isolated context or generation experiments. For the real API send only the user's question, public page and supported session fields. Do not put evaluation files into production ingestion.

Pin code, model identifiers, prompts, index snapshot, cache and web mode in run settings. The original baseline tag predates web fallback and tracing changes. Run paired cold-cache local-only and official-web-enabled conditions. Score retrieval quality on locally supported examples and separately report source misses. If the website supports a fact missing locally, score safe abstention separately from coverage failure and fallback recovery. Evaluate refusal, clarification and escalation by action. Report by product, language, risk and evidence stratum. Keep test labels sealed during tuning.

### 5. Tooling and release

Run from backend in PowerShell. The first command runs offline contract checks. The second checks an assembled bundle for release. Omit --release for drafts. The paths below are examples for Step 6B.

    .\.venv\Scripts\python.exe -B -m unittest discover -s evaluation/tests
    .\.venv\Scripts\python.exe -B -m evaluation.dataset_builder.preflight ..\data\evaluation\shared\annotations\pilot_v1 ..\data\evaluation\shared\snapshots --release

Use contracts.parse on each case and validate_bundle with release=True on the entire reviewed set before converting rows via as_case() and passing per-stage batches to datasets.publish. The generic Step 1 CLI alone does not enforce the extended checks. Preserve the authoring bundle and its hashes separately. Published cases store the annotation inside expected and use the stage folder to identify the projection. Existing manifests cover stage splits.

The preflight checks schema, IDs, source links, dates, snapshot hashes, evidence relationships and selected leakage risks. It cannot verify that text is true, that a reviewer really signed off, or that a table was interpreted correctly. Audit evidence, labels, fixture references, reviewer independence, dataset completeness and split coverage manually before publication. No scored pilot cases are included in Step 6A.
