# AU Sahayak V3

AU Sahayak is a banking information and support assistant for a local AU Small Finance Bank website prototype. A visitor can type or dictate a question, follow up in the same conversation, inspect the official sources behind a reply, and request help when the assistant cannot resolve the issue. An operator can review tickets, monitor response times and refresh the knowledge base.

**Start here** — [Run the app, rebuild knowledge and evaluate it](RUNNER.md). This document describes the V3 source tree. The public demo has a separate deployment history. The model weights, customer data, credentials and evaluation bundles stay outside Git.

## Why the project evolved

| Version | What changed | Why |
|---|---|---|
| V1 | Connected the React portal, FastAPI sessions, LangGraph and a local Qdrant knowledge index. | Establish a working baseline and make the question-to-answer path testable. |
| V2 | Added the CPU hybrid retrieval workflow, parent context, evidence review, staff tools and controlled cloud deployment. DeepSeek and Groq were already available in the later V2 release. | Improve source coverage and make answers, escalation and deployment easier to verify. |
| V3 | Added a conditional FTS5 search, more efficient reranking, multilingual follow-ups, source budgets, claim-level recovery, tracing and two-way voice. | Keep important conditions in the final context, recover useful answers when a claim fails, and support speaking and typing in one conversation. |

## The system at a glance

Two activities run at different times. Ingestion prepares searchable evidence when content changes. At question time the assistant searches that evidence, decides whether it can support an answer, then returns the reviewed response or takes a support route.

~~~mermaid
flowchart TD
    S[AU sitemap, pages, FAQs and selected PDFs] --> C[Discover, render, extract and clean]
    C --> D[Compare records and split changed content]
    D --> P[(SQLite parents and ingestion state)]
    D --> E[FastEmbed dense and BM25 sparse]
    E --> Q[(Qdrant child points)]
    U[Website widget and page key] --> A[FastAPI chat session]
    V[Microphone] --> STT[Local speech recognition] --> U
    A --> G[LangGraph]
    G --> R[Query planning and hybrid retrieval]
    Q --> R
    P --> F[Conditional FTS5 supplement] --> R
    R --> K[Cross-encoder and parent selection]
    P --> K
    K --> W[Evidence selection, writer and reviewer]
    W -->|unresolved evidence gap| B[Optional official web recovery]
    B -->|new evidence for review| W
    W --> O[Final answer and citations or safe next step]
    G -->|direct response or cache| O
    G -->|confirmed escalation| T[(Support tickets)]
    T --> H[Admin dashboard]
    O --> U
    O --> TT[Optional local speech synthesis]
~~~

This is **hybrid, parent–child retrieval-augmented generation** with conversation state and claim-level review. The pipeline retrieves small passages for precision and reads their larger source records for context. The evaluation workbook supplies test cases. Changing a test label does not update the index or train the models.

### Example turn

On the digital savings page a visitor asks *What documents do I need for this?* The page key supplies a product hint. Retrieval also runs across the bank so the system can find relevant policy documents elsewhere. A specific FAQ answer can win the passage ranking while the parent supplies adjacent eligibility conditions. If the visitor then asks *And offline?*, the unresolved product and earlier request can inform the new search. An answer about a different account, or a number from an unrelated fee table, still needs to pass the evidence checks. This illustrates the decision path and makes no claim about the bank's current requirements.

## Implementation map

| Area | Technology and responsibility | Where to read |
|---|---|---|
| Website | React 19, TypeScript, Vite, CSS, local fonts, page routes and chat widget | [Widget](frontend/src/widget), [operator UI](frontend/src/Admin.tsx) |
| Chat API | Python, FastAPI, Uvicorn, Pydantic validation, session and turn handling | [App](backend/app/main.py), [chat routes](backend/app/api/chat_routes.py) |
| Orchestration | LangGraph conditional state machine, typed updates, prompts and traces | [Workflow](backend/app/graph/workflow.py), [nodes](backend/app/graph/nodes.py) |
| Collection | Sitemap diff, browser rendering, HTML parsing and Markdown conversion, PyMuPDF and OCR for document extraction | [Scraper](admin_scraper/fast_au_scraper.py), [ingestion](backend/app/ingestion) |
| Retrieval | FastEmbed, ONNX CPU inference, Qdrant, SQLite FTS5, reciprocal rank fusion and MiniLM | [Search modules](backend/app/retrieval) |
| Generation | DeepSeek live adapter, optional Groq failover, structured output and grounding rules | [Provider](backend/app/deepseek_live.py), [prompts](backend/app/graph/prompts.py), [checks](backend/app/guardrails/grounding.py) |
| Speech | Separate FastAPI worker, WebSocket audio, Faster Whisper, CTranslate2, Silero VAD and Piper | [Voice worker](voice/server.py) |
| Operations | SQLite locally, optional PostgreSQL in deployment, session storage, tickets, usage budgets, latency and refresh history | [Support](backend/app/support), [observability](backend/app/observability.py) |
| Experimentation | Local inspector, Langfuse tracing, Langflow visual experiments, Docker Compose lab | [Local tools](local_tools), [lab stack](compose.lab.yaml) |
| Quality | pytest, unittest, browser tests with Playwright Core, workbook checks, offline benchmarks and live replay | [Backend tests](backend/tests), [evaluation](backend/evaluation), [frontend tests](frontend/tests) |

## How the knowledge base is built

1. **Discover sources.** The scraper reads the AU sitemap, compares URL and modification information with previous records and selects pages for refresh. PDF discovery also examines links on pages. A linked PDF may have no standalone sitemap entry. Discovery, successful download and usable text are three separate checks.
2. **Extract content.** Rendered HTML is cleaned into records with source URL, title, topic and body. FAQ and section anchors help preserve distinct content from a single page. Coverage checks flag stubs, failed renders and losses of text or FAQ content. A previously good record can be retained on degraded refresh. The PDF queue tracks candidates and selections. Cached PDFs go through document text extraction and OCR where needed and available. A challenge page cannot serve as answer evidence.
3. **Identify changes.** Compare record identities, content hashes and ingestion state. The managed refresh stages work, records failures and updates the affected points and parent rows. The raw snapshot, parent store, fingerprint, ingestion state and vector collection belong to one revision. Replacing just one component risks stale or dangling references.
4. **Build a parent per cleaned record.** [StructureChunker](backend/app/ingestion/chunker.py) derives a stable parent ID from the record ID. The parent contains a context header and cleaned body. Several questions can legitimately point to the same parent. Conversely one webpage can contribute several records. A shared ID is useful only if the parent actually contains the required evidence.
5. **Create child passages.** The chunker keeps short anchored sections together, considers Markdown boundaries, fits long pieces to limits and removes duplicate pieces. The configured size and overlap are 1,000 and 150 characters, subject to the splitting strategy and encoder fit. Headers carry source context. The parent stays in SQLite and each child carries a parent pointer and source metadata.
6. **Encode and sync.** BAAI/bge-base-en-v1.5 produces a 768-dimensional dense representation. Qdrant/bm25 produces sparse term weights. Both representations belong to the same child point. Batches are upserted into Qdrant. The state database supports incremental work. FTS5 is built separately from parent text in memory when needed.

**Local reference snapshot** — 16,019 points, 3,773 parent rows and 3,854 ingestion-state records. The points included 9,267 PDF passages across 316 source URLs and 6,752 other passages. The runtime sitemap index reported 1,312 pages. These numbers count different units and can change on refresh. The active V3 data still uses the historical directory name `data/indexes/v2_cpu`. Check `INDEX_VERSION` and the collection before interpreting it.

## What happens during a conversation

The browser opens a session under `/v1/chat/sessions`, synchronizes relevant page and language state, and submits a turn to `/{session_id}/turns` under that prefix. The client handles queued work, polling, cancellation and duplicate submissions. Typed chat can retry a temporary capacity response once. Speech enters the same message path after review. The browser renders the final reply with separate references.

### The compiled LangGraph

[State](backend/app/graph/state.py) carries the question, conversation context, classification, evidence, answer and outcome. Each node returns a validated partial update. The wrapper records elapsed time and routing outcome. A graph node can perform several internal operations, including more than one model call.

| Node | Decision or operation | Next step |
|---|---|---|
| `input_guard` | Validate the input, handle sensitive data and recognize urgent cases or a confirmed ticket action | Blocked → end, urgent → `urgent_assistance`, confirmed → `escalate_ticket`, otherwise `classify_turn` |
| `urgent_assistance` | Give immediate safety guidance for an incident | End |
| `classify_turn` | Resolve intent, previous requests, product clarification, language, cache eligibility and the effective query | Conversation, cache, support, retrieval or direct end |
| `conversation` | Handle a conversational turn that needs no bank evidence | End |
| `use_cached_answer` | Return an eligible stored answer with its evidence | End |
| `retrieve_and_sanitize` | Search, rerank, expand parents and prepare evidence | FAQ → `grounded_answer`, diagnostic route → `diagnostic_question` |
| `grounded_answer` | Select sources, draft, check and review the answer, including bounded recovery | An unanswered evidence gap → `no_evidence_triage`, otherwise end |
| `no_evidence_triage` | Decide what clarification or support step remains useful | End |
| `diagnostic_question` | Ask a focused question or offer help when more information is needed | End |
| `escalate_ticket` | Log the confirmed support request and return the outcome | End |

A follow-up starts a new turn. The graph can combine a short reply with a pending request, refine one request or track several. Guided triage limits repeated clarification. The user can decline support. An unresolved information request by itself does not authorize a ticket.

### Query planning, retrieval and context selection

- **Language and page.** The planner expands common Hindi and Hinglish banking vocabulary for the English index, resolves short follow-ups and retains original terms when useful. A trusted page key can identify the product behind *this account*. The prototype supplies known page metadata and prompts. It does not read arbitrary website content or access a customer's account.
- **Dense and sparse.** [Hybrid search](backend/app/retrieval/qdrant_hybrid.py) embeds the query and asks Qdrant for semantic neighbours and BM25 matches. Reciprocal rank fusion rewards high positions across lists without comparing raw cosine and keyword scores directly. Default global prefetch is 20 per channel with a nominal 12 fused candidates. A scoped pass can boost page hits by 1.35 while retaining a global pass.
- **Variants and lexical coverage.** [Parent expansion](backend/app/retrieval/parent_expander.py) coordinates original, transformed and recovery searches where applicable. Shortlisting preserves useful consensus and diversity. [FTS5](backend/app/retrieval/lexical.py) can supply passages where terms span child boundaries. Its candidate gate requires 4–32 distinct eligible English tokens and at least two non-generic terms. A literal two-word search such as *study loan* cannot trigger that gate on its own. Inspect the effective query before drawing conclusions.
- **Reranking.** [Cross-encoder](backend/app/retrieval/reranker.py) scores the query together with shortlisted passages using Xenova/ms-marco-MiniLM-L-6-v2. Deduplication and similar-length batches reduce repeated work and padding. A passage absent from the candidate pool cannot be recovered by the reranker.
- **Parent hydration and budgeting.** Resolve IDs back to larger records, group supporting hits and select parents, with a default final target of six. The writer receives numbered excerpts under a source budget. Relevant FAQ sections, qualifications and exceptions compete for space. A parent hit can still fail if the specific clause is missing from the excerpt.

### Generation and evidence validation

The prompt definitions are versioned in [prompts.py](backend/app/graph/prompts.py). The table paraphrases their responsibilities. Source numbering is assigned after selection so that the writer, reviewer and citations refer to the same evidence.

| Phase | What the model or code must do | What to inspect on failure |
|---|---|---|
| Interpretation | Preserve the product, prior unresolved requests, requested language and specific constraints | Effective query, page hint and pending turns |
| Writer | Answer from the supplied material in the selected language, separate claims and identify supporting sources | Draft claims, numbers, source IDs and selected excerpts |
| Deterministic validation | Check source references, quoted support, amounts, durations, limits and unsafe output | Rejected claim, missing unit or mismatched condition |
| Reviewer | Assess support and completeness for one request or coverage of all pending requests, including competing evidence | Supported claim IDs, covered turns, omissions and conflict decisions |
| Recovery | Drop an unsupported claim where safe, recheck what remains or request a bounded repair | Retry reason, duplicate draft, lost decision or material exception |
| Delivery | Return the accepted text and supporting citations, or surface the unresolved gap | Compare the draft, audit outcome and final visible reply |

For example, a supported application step can survive removal of an unrelated unsupported detail. If the user's question was about the removed fee, the remaining application steps alone are incomplete. The system must still resolve the fee or acknowledge the gap.

There is **no fixed LLM call count**. Guard and eligible cache paths can use zero calls. A typical grounded turn can involve classification, writing and review. Rewriting, recovery, malformed output and provider failover can change the count. The live DeepSeek adapter specifies `deepseek-flash`. Groq can cover eligible failures when configured and within limits. Count actual usage events per turn. A configured provider can still hit a quota.

When local evidence falls short, the local configuration can try a revised search, cached official evidence and headless web retrieval using the sitemap and AU domain checks. Retrieved material must still pass review. Browser verification, timeouts and missing pages can prevent recovery. Provider outages are a separate failure class. Web access is optional and disabled in offline preview.

## Voice and language

The existing widget accepts typing and speech. A waveform shows microphone activity. Pause and resume control capture, discard keeps the typed draft, and stop inserts an editable transcript. The user chooses when to send it. A failed voice worker leaves text chat available.

The browser streams 16 kHz mono PCM16 audio to `/voice/stream`, with a 60-second recording limit and a shorter 30-second HTTP transcription fallback. Silero voice activity detection separates speech from silence. Faster Whisper runs Kalam Base with CTranslate2 INT8 on CPU. In Auto mode, the detected language accompanies the next turn. Editing the transcript clears that hint. Explicit English, Hindi and Hinglish choices remain available.

Listen and optional Auto-speak use the reply's language. Piper synthesizes WAV audio through `/voice/synthesize`. Indian English uses Spicor. Hindi and Hinglish use Rohan with pronunciation hints and Pratham as a backup. Romanized speech can be ambiguous. Playback does not translate the answer. During local development the speech worker runs on the laptop. In a hosted deployment the browser sends microphone audio and playback text to the configured API over WSS or HTTPS. The speech worker processes these in memory without saving recordings. Sending the reviewed text still uses normal chat storage and may send text to a live provider.

## Support and the admin board

1. An unresolved or service-related turn can receive a diagnostic question or an offer of help. The visitor can accept or decline. Urgent issues have a separate safety route.
2. A confirmed choice reaches `escalate_ticket`. The support store records the request and provides a reference. This is the application's local ticket workflow. A reference demonstrates local persistence only. It does not establish that a bank employee received it.
3. The operator opens `/admin`. The session endpoint `/api/admin/session` uses the admin secret to establish a short-lived cookie session. Mutating operations have origin and CSRF protections. Keep credentials out of frontend bundles and screenshots.
4. The board reads `/api/admin/board`. Review related issues in clusters, inspect tickets, monitor provider consumption, check refresh history and run a controlled refresh. Repeated failures can identify a coverage gap worth investigating.
5. Latency is measured from recorded requests. For nearest-rank P95, sort the durations and take position `ceil(0.95 × n)` starting at one. With fewer than 20 observations, this is the slowest request. Read it alongside sample count, median, average and time window. Search latency, end-to-end chat latency and dashboard load time are different measurements.

Local operational files under `data/sqlite` include `support_ops.db`, `chat_sessions.db`, `provider_usage.db` and the V3 telemetry store `telemetry_v3.db` when selected by `TELEMETRY_DB_PATH`. The separate index directory contains the semantic cache. Old tickets may survive a software upgrade. Keep test identifiers distinct from customer information.

## Observability and deployment boundaries

- The local inspector shows search and parent context without a paid answer. Stage traces help compare query rewriting, candidate ranks, reranking, selected excerpts, draft, rejected claims and final output where diagnostic capture is enabled. Ordinary production logs should exclude raw questions, credentials and sensitive excerpts.
- Chat mode disables Langfuse export. The optional lab uses Langfuse for traces, model usage, estimated costs and timing. Langflow provides a visual retrieval playground. The FastAPI chat service runs the compiled LangGraph. The lab is optional. Its Compose services include PostgreSQL, ClickHouse, Redis and MinIO.
- The separate deployment configuration includes a Vercel frontend, an AWS EC2 Compose backend, Caddy HTTPS routing, PostgreSQL, Qdrant, Parameter Store and controlled GitHub Actions checks. The local Windows launch instructions do not publish these services. Production disables browser fallback. A dedicated CPU speech container behind Caddy serves approved origins with read-only model weights. See section 10 of RUNNER.md for first deployment and rollback. A green build alone cannot verify a running backend.

## How to test a failure

Start with the earliest missing evidence. Use synthetic questions and save the question ID, language, previous turn, page key, workbook hash, index revision, prompt version, provider, cache state and web setting. Use the [runner](RUNNER.md) for commands.

| Checkpoint | Pass condition | If it fails |
|---|---|---|
| Discovery and extraction | Source URL or linked PDF exists and the raw text contains the needed condition | Inspect sitemap, candidates, rendered content, PDF version and OCR |
| Parent and child | Parent contains the evidence and a linked child preserves searchable detail | Inspect cleaning, boundaries, headers and point IDs |
| Query and retrieval | Effective query preserves intent and a relevant child appears in dense or sparse results | Compare original and rewritten queries with the same filters |
| RRF and reranking | Relevant hit survives fusion, shortlist and rerank | Record rank before and after each step, including lexical additions |
| Context | Number, unit, exception and source survive expansion and trimming | Compare parent text with the exact numbered excerpts |
| Writer and reviewer | Draft answers the request and each retained statement has support | Compare prompt inputs, dropped claims, reviewer reason and final text |
| End-to-end | Correct language, appropriate decision, working citations and expected support behavior | Separate routing, outage, cache, UI and consent problems |

Treat failing examples as diagnostics. Fix general retrieval or validation behavior and check unseen cases. Keep answers, policy details and citations grounded in evidence. Keep test labels out of application logic. Version prompts, isolate older indexes and hold other settings constant during comparisons. Evaluate redaction, authorization and ticket consent independently of answer quality.

## V2 and V3 evaluation

The private workbook still has the name `AU_V2.xlsx`. The compared revision starts with SHA-256 `55805482653f`. It contains 205 Cases turns and 30 Website turns. Of the Cases turns, 159 had scoreable evidence and 46 were unscored. Website rows have a separate expected-document measure. Workbook approval and reviewer attribution must be checked separately. Never divide the evidence count by 235.

### Saved offline comparison

| Metric | V2 saved | V3 previous | V3.2 |
|---|---:|---:|---:|
| Hybrid evidence hits | 152/159 | 152/159 | 152/159 |
| Parent evidence hits | 157/159 | 157/159 | 157/159 |
| Final local evidence hits | 157/159 | 157/159 | 157/159 |
| First-rank hits | 102/159 | 102/159 | 102/159 |
| Mean reciprocal rank | 0.7556 | 0.7556 | 0.7556 |
| Website URL in hybrid candidates | 27/30 | 27/30 | 27/30 |
| Website URL in selected context | 23/30 | 27/30 | 27/30 |
| Median retrieval time | 2,794 ms | 2,839 ms | 2,829 ms |
| P95 retrieval time | 6,247 ms | 4,556 ms | 6,444 ms |
| Median reranking time | 2,522 ms | 2,455 ms | 2,390 ms |

**The clearest improvement was keeping the expected website document through final selection.** V2 retained 76.7% and V3 retained 90.0%, a gain of four questions or 13.3 percentage points. The candidate stage already found 27 URLs in V2. The data shows no aggregate evidence recall gain on the 159 scored turns. Median reranking fell by 132 ms, while V3.2 P95 retrieval increased by 197 ms versus V2.

The offline merged-worktree check recorded 157/159 evidence hits and 27/30 document matches. Inspect `C094.1`, `C145.1`, `W005`, `W006` and `W030`. A target-document miss can still have an alternative valid source. A hit alone does not guarantee a correct answer.

### Two saved live Website runs

These are two **V3** trials on the same 30 Website questions. No live V2 baseline is implied.

| Metric | Earlier V3 | V3.2 |
|---|---:|---:|
| Replies with citations | 19/30 | 23/30 |
| Expected URL matched | 12/30 | 18/30 |
| Generated replies | 17/30 | 21/30 |
| Provider calls | 102 | 107 |
| Total tokens | 235,775 | 257,073 |
| Median turn time | 7,752 ms | 7,563 ms |
| P95 turn time | 17,577 ms | 17,710 ms |

The later trial matched six more expected URLs and consumed 21,298 more tokens. Human review should still assess factual support, completeness, language, safety and whether abstaining was appropriate. These historical results predate later changes and do not certify the current voice-enabled build. The saved comparison is under `data/evaluation/v3-review/outputs/au-v3-review/comparison.json`.

## Future work

**UC1 priority — integrate the widget into the actual host website.** Package the existing widget for embedding, map approved host routes to stable page keys, update context on navigation and agree on API origins, session isolation, consent, accessibility and voice permissions. Pilot on a small set of pages and verify direct visits, navigation, citations, ticket handoff and fallback to typing.

Additional candidates are to review the five remaining benchmark misses against current source material, add unseen multilingual voice tests, measure latency under concurrent traffic, and validate any bank-side ticket integration with its owner. These are proposed follow-ups.
