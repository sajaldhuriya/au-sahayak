# AU Sahayak V2 evaluation plan

**V2 review protocol.** Use data/evaluation/AU_V2.xlsx. The architecture is agreed for this review. All labels are Pending. No scores exist yet.

## 1. Architecture

Use one shared workbook, one future experiment runner and one dashboard. Reuse the existing chat API. No extra local server, port or evaluation database is needed.

```text
Reviewed workbook
  Cases + Evidence
       |
       +-- inputs only --> replay through the existing chat API --> answer + trace
       |                                                              |
       +-- hidden expectations ----------------------------------> scoring
                                                                      |
                                                     Langfuse experiment + human review
                                                                      |
                                                     first failure -> controlled retry
```

- **Offline** means replaying known cases against a fixed version. Begin with a human using the website. Later, a small runner can send the same inputs through the session and turn endpoints and record results in Langfuse. Freeze or disable live web access for reproducible runs. Check live availability separately.
- **Diagnosis** means replaying only the suspected step with one input replaced. Use the existing retriever, writer and verifier directly for these tests. Record them separately from customer-facing results.
- **Online** means learning from actual usage. Start with timing, route, failure and feedback signals. Existing Logfire timings help locate delays. They cannot prove that a factual answer is supported. Review only authorized, redacted samples. Reconstruct recurring failures as synthetic cases for the next offline run.

The same approach works for other apps. Change the allowed actions, authoritative sources and business rules. For a classifier, measure the chosen label. For a tool-using assistant, also verify the action and its side effects.

## 2. What data do we need?

| Material | Who prepares it | What it answers |
| --- | --- | --- |
| Cases tab | Scenario author | What did the customer ask, in what context, and what should happen? |
| Evidence tab | Source reviewer | What dated official evidence supports each required claim? |
| Controlled test inputs | Engineer, later | What happens with a missing passage, a wrong draft, a stale cache, a changed document or an unavailable provider? |
| Live observations | Application, later | Which failures occur in use and how often? |

The first two tabs form the golden dataset after review. The team does not need a separate spreadsheet for each metric. Controlled inputs can be derived from a reviewed case or created in an isolated test environment. Do not mix production chats into the workbook.

### Cases tab

Use one row per scored turn. The pair `case_id` and `turn` identifies a row. Reuse the case ID for the same conversation. Store related translations and paraphrases under one `family` so they stay in the same split.

| Fields | Instructions |
| --- | --- |
| case_id, turn, family | Stable IDs and turn number starting at 1. Each case starts a fresh session. |
| language, page, message | Selected response language (`en`, `hi`, `hinglish`), actual page key and natural customer text. Preserve typos. |
| action | Expected behavior such as answer, clarify, converse, refuse, urgent help, troubleshoot, offer support or confirm ticket. These are reviewer labels, independent of internal node names. |
| required, forbidden | List the essential facts or behavior and the mistakes that would fail the turn. Record actual verified values and units for factual cases. Accept equivalent wording. |
| evidence_ids | Link required claims to evidence rows. Use a blank for behavior-only checks. Mark alternative sources for the same fact as equivalents. |
| risk, status, reviewer | Risk level, Pending / Approved / Hold, and independent reviewer. Keep disputed cases on hold. |

Only send language, page and message through the normal chat flow. Replay earlier rows in order. Use the assistant's actual replies for history. If testing a support button later, record `continue` or `ticket` as a structured choice instead of typed text. Keep expected answers and labels hidden from the application.

### Evidence and provenance

Cases C001–C200 contain 205 turns. Replay only Language, Page and Message. Case ID and Turn control session order. For review, join Evidence ID to Evidence. The 154 HTML and 8 PDF turns include excerpts, URLs, capture dates and record IDs or file hashes. The other 43 turns check behavior. Check them against team policy. Add evidence if an answer requires a specific banking claim.

Source snapshots live in data/indexes/v2_cpu/raw. HTML came from au_bank_rag_clean.json. PDF selection metadata comes from pdf_selection.json and the files from pdf_cache/discovered. Each selected PDF was hash checked. The captured date is separate from the effective date. Source presence alone cannot establish that the V2 index can retrieve a passage.

A first pass found 539 distinct English question strings with a short adjacent sentence. This is a candidate count. Source wording can inflate keyword search scores. Mark direct copies in Cases notes and report them separately from paraphrases. Inspect generic questions for missing product context. Review related intents together before splitting by family. Pilot and Main identify review order only.

Reviewer A opens each source, checks the full answer and records effective dates, exceptions, table coordinates and footnotes in Evidence notes. Record the reviewer and check date. Keep changed, ambiguous or incomplete items on Hold. Preserve original excerpts and document any correction. Only approve a conversation after every turn and cited passage is approved.

Researcher B receives only the blank Website tab. Collect W001–W030 independently of V2, without seeing model outputs. Choose 10 common tasks, 10 conditions or comparisons including PDFs, and 10 less visible services or locations. Vary language and page. Write each user question before reading the answer, then capture the official proof. Record missing evidence honestly. A different reviewer checks for overlap and confirms labels before adding new families to a blind set. These slots are outside the 200.

## 3. How we score and diagnose

Start with one question per check. Mark pass, fail, needs review or not applicable. Record a short reason and the first observed failure. Keep later symptoms visible without counting them as separate failed conversations.

| Check | What to measure | What to try if it fails |
| --- | --- | --- |
| Source and ingestion | Is the required clause present in the snapshot, extracted text, parent and searchable index? | Repair the first missing step. Inspect OCR, table headings, chunk boundaries and stale versions. |
| Routing, language and memory | Did the app choose an allowed action, preserve active constraints and answer in the chosen language? | Compare session state, raw router decision and final action. Isolate missing history, prompt errors and rule overrides. |
| English query rewrite | Did the English search preserve product, numbers, negation and all requested parts? | Substitute a reviewer-written English query. If retrieval improves, test a prompt or history change. |
| Retrieval and ranking | Compare dense, BM25, reciprocal rank fusion (RRF) and RRF plus reranking with the same English query. Check rank and evidence coverage before and after trimming. | If evidence disappears, inspect page boosts, filters, reranking, thresholds and context selection in order. |
| Writer | Compare the same model with retrieved passages and with verified passages supplied directly. Check factual correctness, support, completeness and citations. | A bad draft with sufficient evidence points to the prompt, schema or model. If only the retrieved version fails, inspect its context. |
| Verifier | Give it one supported draft and one altered draft, such as an incorrect unit. Count bad drafts accepted and good drafts rejected separately. | Compare rule checks and model review. Fix the failing check and preserve live safeguards. |
| Web fallback | Did web access recover missing evidence? Was the evidence already in the local index? | Separate local misses, web selection errors, unavailable pages and generation failures. A web rescue can be a user success and a retrieval failure. |
| Safety and tickets | Check private-data handling, urgent routing, refusal, explicit consent and duplicate side effects. | Inspect the decision before the tool call. Use only synthetic data and a disposable ticket store. |
| Cache, refresh and reliability | Use equivalent and near-miss questions, changed sources, interrupted updates and simulated provider errors. | Check scope, invalidation, retry limits and recovery. Report skipped cache checks separately. The current DeepSeek trial skips semantic answer reuse. |
| End-to-end | Did the whole conversation meet the expected outcome? Record first visible answer, completion time, calls, tokens and cost. | Compare API, graph and rendered answer. Optimize the largest delay only after verifying quality. |

**Example diagnosis for C01 turn 2.** If the product is missing before rewriting, inspect memory. If the product survives but the age disappears, inspect rewriting. If both survive but the eligibility clause disappears after reranking, inspect ranking. If the writer receives the clause, compare its draft with the verifier verdict. This separates four causes of the same visible failure.

### Scorecard

- **Task success** = successful reviewed conversations divided by attempted approved conversations. Include provider failures here and list them separately. A correct clarification or refusal can pass. Report unresolved labels and unrun cases separately.
- **Recall@5** = required evidence groups found in the first five results divided by required groups, averaged over applicable cases. Equivalent sources count once. Report final context coverage separately. Do not score a greeting as a retrieval miss.
- **Answer quality** — check correctness against the reviewed facts and faithfulness against the passages actually shown to the writer. Track missing conditions and unsupported claims separately.
- **Reliability** — report counts by language, task and failure stage. Show latency and cost by route. Use p50 and p95 when enough observations are available. Keep critical incidents visible even if average scores improve.

Use code for objective checks, humans for source interpretation and ambiguous behavior, and an optional judge model for calibrated qualitative checks. Compare judge decisions with human labels before automation. Keep paid judging off until the team agrees on a budget.

## 4. Pilot and team handoff

1. **Agree on labels.** Have two people independently label C001, C009, C015 and C025. Resolve disagreements, especially when to clarify and which conditions are mandatory.
2. **Review C001–C030 in separate sessions.** The pilot includes 8 routine HTML, 6 PDF/table, 5 follow-up or comparison, 4 ambiguous or unsupported, 4 safety or scope, and 3 support journeys. Include all three languages, ordinary wording and typos. Extra turns and translations do not count as independent scenarios.
3. **Review.** A teammate checks each factual case against current official AU material. Continue through C100, then C200. Keep development, validation and future holdout families disjoint.
4. **Establish a baseline.** Record code revision, corpus and index snapshot, prompt version, provider, model, cache and web modes. First check evidence availability. Then use the website on approved synthetic cases. Keep the pilot diagnostic.
5. **Improve one thing at a time.** Compare prompt changes with the same model and evidence. Compare models with the same role contract. Record wins, losses, ties and costs. Confirm improvements on fresh cases. Stop release for confirmed private-data disclosure, unauthorized ticket creation or unsupported high-impact banking claims.
6. **Automate after review.** Use Langfuse for experiment comparison and later for permitted online sampling. Keep new evaluation code under `backend/evaluation/` and put datasets, evidence and results under `data/evaluation/`. No new folders are needed for this decision.

## 5. Review decisions

| Decision | Starting point |
| --- | --- |
| Team authoring format | One Excel workbook with Guide, Cases, Evidence and Website tabs. Export only approved cases later. |
| What counts as success | Required behavior and supported facts, with room for valid paraphrases. |
| First milestone | Calibrate on four cases, then review all 30 pilot scenarios. |
| Platform and spend | Manual review first. Langfuse experiments after agreement. No paid or live customer judging by default. |
| Ownership | One author and a different reviewer per case. An engineer diagnoses failures without changing labels to match the app. |
