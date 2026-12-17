# AU Sahayak V2

A React banking portal and FastAPI assistant for public AU information. LangGraph handles conversation, evidence checks and demo support tickets. The active V2 design combines BGE and BM25 search in Qdrant, reranking and parent documents in SQLite.

## Start here

- **Existing installation** — Start Docker Desktop and run `powershell.exe -NoProfile -File .\scripts\start.ps1` from the repository root.
- **New teammate** — Follow [first-time setup](RUNNER.md#first-time-setup-for-v2). A clone contains code and tests. The local index, raw sources, evaluation data and credentials are excluded. See the [data map](data/README.md) before building an index.
- **URLs** — [Portal](http://localhost:5173), [staff dashboard](http://localhost:5173/admin), [API docs](http://127.0.0.1:8001/docs). Use the portal origin for chat requests so cookies and CSRF checks work.
- **Review** — [Project guide](PROJECT_GUIDE.md), [run commands](RUNNER.md) and [future improvements](FUTURE.md). For deployment see the [production checklist](PRODUCTION.md).

## Evaluation handoff

V2 is the code snapshot for team evaluation. Full V2 quality scores are pending. [Read the agreed evaluation plan](backend/evaluation/README.md#v2-team-plan) before running anything. The existing evaluation scripts are retained for historical comparisons and diagnostics. Langfuse experiment uploads are opt-in. Keep credentials and reviewed datasets local.

Please work on a separate branch. Record the index, dataset, prompt and model versions for each experiment. Keep expected answers outside the chatbot, and use isolated stores for test tickets and refreshes. Do not commit keys, private chats, customer records, local databases or model caches.

## What the demo does

Open a product page, launch chat and select Trace to inspect timings and routing. The staff dashboard groups demo tickets and can refresh the active knowledge base. A ticket stays in a local queue. No request is delivered to bank staff. A refresh can update stored evidence and take significant CPU time.

The launcher uses an existing Qdrant container. V2 uses port 6337 and collection `au_bank_rag_v2`. The root Compose service still describes the original V1 server on port 6333. Keep the two indexes isolated.
