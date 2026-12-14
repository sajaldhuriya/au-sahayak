# AU Sahayak

AU Sahayak is the AUreka public banking portal and chat assistant. The React site uses the existing AUreka design and reviewed page content. Chat uses the FastAPI session and turn endpoints, LangGraph, and the local Qdrant index.

## Run in VS Code on Windows

1. Open the project root in VS Code and start Docker Desktop.
2. Run **Tasks: Run Task → AU Sahayak: Start local stack**, or run this command in a PowerShell terminal.

   ```powershell
   powershell -File .\scripts\start.ps1
   ```

3. Open [the portal](http://localhost:5173). Use the **Open AU Sahayak in Edge** launch profile to attach a VS Code browser debugger. [Swagger UI](http://127.0.0.1:8001/docs) lists the live endpoints.

The script starts the existing Qdrant container if needed, verifies that `au_bank_rag` is populated, starts FastAPI with `backend/.venv`, and installs frontend dependencies with `npm ci` if missing. It opens the portal after the API proxy passes its health check. Use `-NoBrowser` for unattended runs. Startup logs are in `run-logs/`. The script never runs ingestion or recreates the Qdrant container.

### Individual services

Run each block in a separate terminal from the project root.

```powershell
docker compose start qdrant
```

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

```powershell
Set-Location frontend
npm.cmd ci
npm.cmd run dev
```

The portal serves `/`, `/savings`, `/digital-savings`, `/value-savings`, `/fees`, and `/support`. Vite proxies `/v1`, `/api`, and `/health` to FastAPI. Keep the browser requests on the portal origin so the HTTP-only cookie and CSRF protections work. Copy `frontend/.env.example` to `frontend/.env` if you need to override the Vite proxy target.

## Inspect an answer

Open the launcher and select **Trace**, or add `?debug=1` to a page. Completed answers show assistant latency, cache hits, and the validation and graph stages that ran. A retrieval turn can show Qdrant search, reranking, hydration, optional web search, and the answer provider. Conversation-only turns skip retrieval. The intent stage shows whether the turn used local routing, the structured Groq classifier, or the local fallback. The trace carries stage names, outcomes, timings, and result counts.

Troubleshooting uses the stored diagnostic state. A **Demo ticket logged** reference confirms that the issue was recorded in the local staff queue. For account-specific assistance or current prices, follow the official AU Bank links in the portal.

## Verification

```powershell
# In frontend/
npm.cmd run typecheck
npm.cmd run build
npm.cmd run test:browser

# In backend/
.\.venv\Scripts\python.exe -m pytest -q
```

The Playwright suite needs the local stack running and Microsoft Edge installed. Set `AU_BROWSER_CHANNEL=chrome` to use Chrome. It saves desktop and mobile captures in `frontend/test-results/`. It exercises the real API, including creating a synthetic local demo ticket. The expiry and connection-loss UI checks simulate the corresponding browser responses.

## AU source evaluation

`data/golden_eval/au_qa_5000.jsonl` is generated from the fast scraper’s saved official AU pages. Each row contains an extractive reference answer, URL, and source record ID. Template variants share reference passages. The chatbot does not use this file as an answer source.

Run the following from `backend/` with the stack online.

```powershell
.\.venv\Scripts\python.exe evaluation/faq_dataset.py
.\.venv\Scripts\python.exe evaluation/benchmark_qa.py
.\.venv\Scripts\python.exe evaluation/benchmark_chat.py
```

The first benchmark checks all questions against the indexed evidence and Qdrant’s first-stage dense and sparse retrieval. The chat benchmark samples the live flow and reports citations and reference overlap. Neither metric by itself establishes factual correctness.

Use `python -m app.ingestion.pipeline` to incrementally index the saved scraper output and the official source documents listed in `data/raw/official_source_documents.json`. The PDF importer keeps each account column together with its fee row labels and links to the original page.
