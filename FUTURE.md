# AU Sahayak V2 — Future corrections and improvements

Updated 16 December 2026. This backlog covers the walkthrough through backend/app/graph. Later folders have provisional notes from earlier discussions. Check an item only after recording evidence of the result. Keep commands in [RUNNER.md](RUNNER.md) and implementation notes in [PROJECT_GUIDE.md](PROJECT_GUIDE.md).

**Priority** — P0 before public access, P1 for the next quality review, P2 for maintenance or deployment planning. Items labelled experiments need measurement before adoption.

## V2 evaluation handoff

- [ ] P1 — Follow the [team evaluation plan](backend/evaluation/README.md#v2-team-plan). Review the pilot first. Keep legacy checks until the new experiments cover their useful behavior. Archive redundant scripts only after comparison.

## Root, editor files and backend setup

- [ ] P2 — Finish the guide as each folder is reviewed. Verify the runner from a clean checkout without editor tasks. The empty .github folder and .vscode were removed. Reintroduce shared tooling only for a documented need.
- [ ] P0 — Before publishing, inspect tracked files for secrets, chat exports, local databases, logs and generated artifacts. Keep sanitized examples and reproducible setup instructions. Preserve evaluation data and V1/V2 isolation. Wait for owner review before pushing.
- [ ] P2 — Empty Dockerfiles were removed. Choose a deployment target before adding container build files. Verify a fresh installation from backend/requirements.txt with tracing disabled and enabled.

## admin_scraper and the refresh pipeline

The 15 December manual refresh in data/indexes/v2_cpu/refresh_status.json finished **partial**. Of 1,314 eligible pages, 131 were scanned and 38 failed. Of 156 PDF checks, 132 reported issues. Extraction separately completed for 314 files. The run upserted 304 child chunks and deleted four stale points. These counts describe different stages. A completed index update alone cannot establish source coverage.

- [ ] P1 — fast_au_scraper.py. Group failures by approved redirects, inaccessible pages, timeouts and empty rendered content. Check sitemap, navigation, dynamic FAQs and tables against independently sampled AU pages. Retry transient failures with limits. Keep off-site redirects blocked.
- [ ] P1 — pdf_discovery.py. Audit selected, held, excluded and review samples. Check alternate editions, query-dependent URLs, duplicate content and effective dates. Track the path from discovered URL to verified page, chunk and searchable point.
- [ ] P1 — browser_pdf.py and backend ingestion. Compare standalone and dashboard downloads on the same set. Keep both until their callers and recovery behavior are covered. Separate download failures, OCR gaps, table errors and withdrawn editions. Review incomplete pages against originals before publishing. Retain the last verified copy with its age where appropriate.
- [ ] P1 — Confirm a repeat refresh with identical sources generates no new embeddings unless repairs are needed. Test interruption, resume, deletion and failed replacement. Display remaining work, failure reasons and stale sources separately. Preserve scraper tests.

## backend/app/api

- [ ] P0 — telemetry_routes.py exposes GET /api/telemetry/summary without a route-level admin check. Restrict it or retire it after checking callers. Verify anonymous access is denied and the authorized dashboard still works.
- [ ] P0 — admin_routes.py and chat_session_store.py. Verify admin permissions, cross-session isolation, expiry, rate limits and redaction before deployment. Test simultaneous refresh requests and cancellation during a turn.
- [ ] P2 — chat_routes.py retains three deprecated /api/chat routes. Inventory test, evaluation and external callers and migrate to /v1/chat/sessions before removal. Preserve event streaming, polling, cancellation and history.
- [ ] P1 — Measure time to first progress, first verified answer visible and completion separately. Keep unverified drafts out of the UI.

## backend/app/cache

- [ ] P1 — main.py marks the live client as a trial and chat_routes.py skips semantic answer caching for that mode. Decide on a separate cache setting after measuring cold and warm responses. Keep evaluation runs isolated. Track web-page caching separately.
- [ ] P1 — semantic_cache.py starts hit_count at one and increments on lookup. Count insertions, candidate matches, rejected matches and answers actually served separately. Confirm one insertion and one accepted reuse report one served hit.
- [ ] P1 — Experiment with the current 0.94 similarity threshold and 24-hour expiry using paraphrases and near misses across amounts, dates, products, languages and page contexts. Verify invalidation on refresh, interrupted writes and model changes. Exclude personal, unresolved and support turns.
- [ ] P2 — Measure SQLite candidate lookup latency and memory as the cache grows before changing storage.

## backend/app/graph

- [ ] P1 — nodes.py, dialogue.py, conversation.py and offline.py combine LLM decisions with keyword and pattern rules. Trace which route won and why. Compare multilingual follow-ups, topic changes, refusals and provider outages. Narrow brittle overrides while preserving independent safety, privacy and consent checks.
- [ ] P1 — prompts.py. Benchmark English search rewrites for preservation of names, amounts, negation and prior constraints. Check the final answer language separately. Hold the index and model fixed for each prompt comparison.
- [ ] P1 — Check evidence coverage for every part of a question. Report failed retrieval, failed verification, web fallback and clarification separately. Measure time and tokens spent on translation, expansion, retries and audits. Keep verification intact.
- [ ] P0 — urgent.py and support. Review emergency source freshness and conflicting contacts. Verify immediate safety guidance, explicit ticket choice, refusal and duplicate submissions. Current escalation records a demo cluster. Confirm a real support integration before claiming delivery to bank staff.
- [ ] P2 — Split nodes.py by responsibility only after route and state-transition tests exist. Keep workflow.py as the graph map. Verify trace labels match active paths and debug text stays private.

## backend/app/ingestion

- [ ] P1 — delta_detector.py, refresh.py and qdrant_sync.py. Record the embedding model revisions and chunking settings with each index. Existing point reuse compares payload fields, and ensure_collection only creates missing collections. Check vector dimensions and model compatibility before reuse. Test switching to a different model with the same dimensions in an isolated collection.
- [ ] P1 — pipeline.py and refresh.py. Repair checks and checkpoint reuse currently depend on a progress callback. Separate recovery behavior from progress reporting. Verify the CLI and dashboard both recover a missing point, an interrupted batch and a missing collection safely.
- [ ] P1 — embedder.py. Validate dense and sparse batch lengths before combining results with zip. Simulate one missing vector and confirm every entry point stops before publishing incomplete data.
- [ ] P1 — pipeline.py. Test interruptions after Qdrant writes and before SQLite commits. On retry, verify parent records, point IDs and cache revision agree before serving an updated index.
- [ ] P2 — chunker.py. Sample FAQ pairs and multi-row PDF tables after splitting. Check that headings, units and conditions stay attached to values and that each child resolves to its parent.

## backend/app/retrieval

- [ ] P1 — parent_expander.py. Keyword and URL rules can put PDF schedule columns or product listings ahead of reranked parents. Newly injected candidates receive a fixed 1.0 score. Compare against scoring all candidates together, especially for similar products, outdated editions and multi-product questions. Track which relevant sources are displaced.
- [ ] P1 — calibration.py and reranker.py. Cross-encoder scores and fallback reciprocal rank fusion scores use different scales. Evaluate separate evidence thresholds and measure false matches from the first-ranked keyword recovery rule. Check model output length and finite values before assigning scores.
- [ ] P1 — qdrant_hybrid.py. Category filters can exclude relevant documents and both search and reranking favor the current page. Test topic switches, incorrect page context and cross-category queries. Compare a broader retry on weak evidence before web fallback.
- [ ] P2 — official_browser.py and web_search_tool.py. Track cache hits separately from usable excerpts. Measure cumulative provider latency, timeouts and unnecessary searches. Test a shared deadline across providers while preserving approved-source and privacy checks.

- [ ] P1 — Retrieval and ingestion. Compare BM25, dense, hybrid and reranked results using the same evidence labels. Check parent expansion, PDF table context, stale versions and unnecessary web searches. Measure Recall@5, reciprocal rank and citation support.

## backend/app/support

- [ ] P0 — known_issues_kb.py and models.py. The admin API requires an explicit AU URL and a resolved cluster, but the promoter itself accepts a default URL and does not enforce resolved status. Centralize checks for every caller. Verify the reference supports the published answer and record reviewer and revision details.
- [ ] P1 — clustering.py. A repeated submission can increment the count even if the session is already listed. Use a unique escalation ID per confirmed report and test retries, distinct issues from one session and concurrent updates.
- [ ] P1 — clustering.py. Matching considers all active categories. Measure incorrect merges and missed duplicates across categories and languages. Minimize retention of sample queries, session identifiers and page URLs.
- [ ] P1 — known_issues_kb.py. Simulate interruptions between vector upload, parent storage, ticket status update and cache clearing. Verify safe retries, reconciliation and withdrawal of obsolete resolutions.

## backend/app root

- [ ] P1 — config.py. The settings accept both the project and working directory .env files, while LiveSettings reads the project file. Use consistent precedence. Verify startup from both directories selects the same provider, Qdrant collection and SQLite paths for the intended version without logging secrets.
- [ ] P1 — main.py. The /health status depends on collection existence. Add a separate readiness check for index compatibility and parent data. Test an empty collection, a missing parent database and network timeouts without making paid model calls.
- [ ] P2 — deepseek_live.py and llm_resilience.py. Make the fixed DeepSeek model and token budget configurable. With simulated failures, verify cooldown, cancellation and bounded retries without repeating ticket actions. Keep the live trial separate from evaluation.
- [ ] P2 — observability.py and trace_export.py. Define local JSONL retention and disk limits. Check that expired traces are removed, export errors leave chat available and exported spans exclude customer text.

## Later folders — provisional checks

- [ ] P0 — Guardrails and observability. Review input, retrieved content, outputs and logs for sensitive data. Test multilingual false positives and false negatives. Keep raw customer text out of shared dashboards.
- [ ] P1 — Evaluation and data. Freeze a reproducible V2 snapshot and complete the held-out comparison with V1. Report coverage, routing, memory, groundedness, safety, tickets, cache reuse, p50/p95 latency and tokens by language and source type. Separate provider failures and offline results. Never turn evaluation answers into runtime facts.
- [ ] P2 — Frontend and deployment. Recheck reading position, expandable citations, refresh progress and ticket status. Benchmark hosted embeddings against existing BGE using a separate index. Plan persistent storage, backups, restore, worker scheduling and costs before choosing a host. Keep the current index unchanged.

## Research experiments

- [Query Rewriting for Retrieval-Augmented Large Language Models](https://arxiv.org/abs/2305.14283) — compare original, rewritten and combined queries on the same held-out turns.
- [Lost in the Middle](https://arxiv.org/abs/2307.03172) — move the supporting passage within a fixed context and measure changes in answer accuracy.
- [RAGAS](https://arxiv.org/abs/2309.15217) — separate context relevance, faithfulness and answer quality. Cross-check automated scores against manually verified AU evidence.

For each change, record the failing stage, dataset version, index revision, prompt version, model, before and after metrics, regressions and rollback procedure.

## UC1 interface requirements deferred until after staging

- [ ] P1 — Voice input. Let customers dictate in English, Hindi and Hinglish, review and edit the transcript before sending, and use text when microphone access is unavailable. Request consent, avoid retaining audio and apply the same privacy checks as typed chat. Test recognition and answer quality across all three language modes.
- [ ] P1 — Embeddable chatbot. Reuse the chat UI in a lightweight, versioned JavaScript widget that an authorized website can load with one script tag. Support branding, placement, language and behavior. Verify page awareness without sensitive URL data, origin restrictions, session isolation, accessibility and load time on a separate demo page. An npm package is an optional alternative.
