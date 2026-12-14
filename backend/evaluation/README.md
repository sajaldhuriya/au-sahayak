# AU Sahayak evaluation infrastructure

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
- `00_observability/` and stages 01–16 each have `datasets/`, `runs/`, `comparisons/` and `reports/`. Stage identifiers are in `configs/evaluation.yaml`.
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
