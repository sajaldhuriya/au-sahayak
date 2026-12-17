# AU Sahayak | V2 deployment decision and V3 roadmap

## Release decision

Use V2 for private staging. Keep real customer traffic and real ticket submission disabled. The saved results describe the earlier DeepSeek trial. The V2 release candidate enables eligible answer caching and per-call Groq fallback. Both passed offline simulations. Neither change has a live production-quality result yet.

The local Git tag `v2.0.0-rc.1` freezes the source and documentation. The workbook, index, environment, operational databases and reports stay outside Git. Keep the original `baseline-v2` tag unchanged. See [RUNNER.md](RUNNER.md) for commands.

### Before public traffic

1. Resolve or withhold ambiguous financial information. Reproduce lost comparison operators and conflicting terms on independent samples, including fees, rates and eligibility. Verify that an incorrect condition never reaches a customer. Treat this as a release gate.
2. Confirm authorization to send sanitized prompts and evidence to both providers. Verify the deployed API keys, structured outputs, timeouts, cancellation and behavior when both providers fail. Keep safety checks before cache use. Verify that a failed primary never duplicates an action.
3. Deploy behind HTTPS with the actual frontend origin configured. Prefer same-origin routing for strict session cookies. Keep admin credentials server-side, restrict access to administration, limit requests, set provider budgets, disable query debugging and review telemetry retention.
4. Provision private Qdrant and persistent storage for the matching V2 parent database, ingestion state, sessions, support and cache. A hosted service cannot access the laptop's loopback endpoint. Restore a backup in staging and verify index revision and cache invalidation. Use a single writer for refresh jobs.
5. Repeat the demo ticket consent and decline flows with synthetic sessions. Keep the UI explicit about demo status. Verify that billing, support or web requests are never repeated by model failover.
6. Review financial and safety labels independently and test with real deployment concurrency. Stop rollout on unsafe answers, repeated model outages, stale cache hits or missed urgent routes. Roll back the app and matching index revision together.

## V2 baseline

| Stage | Saved result | Limitation |
| --- | --- | --- |
| Dataset | 200 conversations, 205 turns, 162 evidence records | No approved labels or independent website cases. 81 of 154 retrieval questions use source wording. |
| Ingestion | 159/162 anchors, 15,470/15,470 expected vectors | Only 5/8 PDF anchors. Review 80 records with no points before deciding whether to index. |
| Retrieval | Rewrite + RRF found 144/154 at 10, combined found 142/154 | No page expansion or web fallback in the isolated comparison. |
| Context | 147/154 after expansion, 142/154 at first writer input | Literal matches can miss paraphrases. Five anchors disappeared during sanitization. |
| Drafts | Golden 149/151, retrieved 145/151 strict successes | Same writer and judge model. Three cases lacked writer inputs. |
| Live | 140/163 cited answers, 24 structural failures, 3 technical, 178 pending review | Initial safety unavailability was 179/205. Results mix original and recovery attempts. Citation coverage is not accuracy. |

The team’s [Langfuse workspace](https://cloud.langfuse.com/) stores diagnostic score records. Inspect the original local reports under `data/evaluation/results` for the question, claim and trace details.

## Ranked V3 corrections

Run independent dataset verification in parallel from day one. For each change compare the same questions, source snapshot, prompt versions and load against V2. Keep cold and warm runs separate.

| Rank | Priority | Correction | How to check it |
| ---: | --- | --- | --- |
| 1 | P0 | Harden DeepSeek connections. Isolate failed streams, bound timeouts and release cancelled work. | Simulate dropped streams under load. Check that other sessions complete. |
| 2 | P0 | Improve cooldown and recovery. Extend V2 per-model isolation with controlled health probes and bounded retry budgets. | Exercise 401, 429, 5xx and recovery. Verify no duplicate tickets or bypassed safety checks. |
| 3 | P0 | Preserve financial operators, dates, units, row scope and numeric boundaries in HTML and PDF cleanup. | Compare text before and after cleaning around each boundary, including equality. |
| 4 | P0 | Diagnose identifier, amount and period checks and accepted drafts that become clarifications. | Inspect each rejection and test valid and contradictory claims separately. |
| 5 | P0 | Resolve conflicting evidence using product scope, authority and effective dates. | Test overlapping fee schedules and require abstention when applicability remains unclear. |
| 6 | P1 | Apply reranking selectively. Benchmark no rerank, conditional rerank and alternative models. | Compare paired Recall@10, Hit@1, MRR and CPU latency by language. |
| 7 | P1 | Validate and tune V2 caching under real traffic. | Test fresh sessions, paraphrases, false hits, locale separation, TTL and refresh races. |
| 8 | P1 | Improve intent classification and clarification decisions. | Review the 19 answer cases routed to clarification. Measure false clarifications on new examples. |
| 9 | P1 | Distinguish public policy questions from private account requests. | Measure false blocks alongside unsafe allowances and urgent routing. |
| 10 | P1 | Preserve unresolved topics across follow-ups and reset on genuine topic changes. | Test pronouns, corrections, product switches and mixed languages across several turns. |
| 11 | P1 | Preserve names, negation and numbers during rewriting. Compare original English and translated retrieval. | Track gains and regressions separately for English, Hindi and Hinglish. |
| 12 | P1 | Improve explicit support requests, diagnosis and consent. | Test immediate requests, 3–5 unresolved turns, decline, confirmation and idempotency. |
| 13 | P2 | Improve PDF extraction, reading order and table structure. | Add independent PDF references, numeric checks and reviewed OCR samples. |
| 14 | P2 | Bound web fallback and validate freshness and provenance. | Separate search attempts, accepted evidence, cache hits, timeouts and unsupported results. |
| 15 | P2 | Improve parent diversity and retain matched passages when trimming. | Compare full parent and final context coverage, including long pages and tables. |
| 16 | P2 | Tune dense and sparse fusion, prefetch depth and alternate queries. | Run a fixed development grid and evaluate the selected configuration once on the holdout. |
| 17 | P2 | Reduce prompt duplication, excessive context and avoidable model calls. | Compare tokens per turn, latency and answer quality at equal load. |
| 18 | P3 | Independently verify labels and expand website, multilingual, PDF and dialogue cases. | Track reviewer approval and score unseen product families separately. |
| 19 | P3 | Calibrate grading with a second model and human review. | Compare disagreement, abstention and unsupported claims on a stratified sample. |
| 20 | P3 | Automate regression checks and operational monitoring. | Use GitHub Actions for offline gates, Langfuse for experiments and Logfire for redacted traces. |

## V3 single-call small talk

For a standalone greeting or other harmless social turn, the first LLM should classify the message and return the localized reply in the same structured response. Target one model call total, including the safety decision. Keep local privacy and urgent-incident checks first. Validate the reply before displaying it. No second model, retrieval, web search or ticket action is needed for a successful greeting.

Use the full message and conversation context. A greeting combined with a banking question, an unresolved follow-up or an urgent report must follow the appropriate protected route. Never serve banking facts from the social reply. If the combined decision is unsafe or uncertain, withhold that reply and use the existing guarded path. Verify one-call traces in English, Hindi and Hinglish and compare safety outcomes before enabling this in production.

## Recommended V3 architecture

```mermaid
flowchart TD
    A[Turn and page] --> B{Local privacy and urgent checks}
    B -->|Eligible| B1{First LLM safety and intent decision}
    B1 -->|Unsafe or urgent| C
    B1 -->|Standalone social turn| B2[Validate same-call reply]
    B2 -->|Valid| Z
    B2 -->|Invalid| C
    B -->|Unsafe or urgent| C[Safe response or urgent assistance]
    B1 -->|Other allowed requests| D[Resolve conversation and cache eligibility]
    D --> E{Current verified cache hit?}
    E -->|Yes| F[Recheck scope and revision]
    F -->|Valid| Z[Respond]
    F -->|Stale| G
    E -->|No| G{LLM routing and English rewrite}
    G -->|Conversation| Z
    G -->|Ambiguous| H[Ask focused clarification]
    G -->|Support| S[Safe troubleshooting]
    G -->|Banking| I[Dense and BM25 search]
    I --> J[Hybrid RRF]
    J --> K{Rerank needed?}
    K -->|Yes| L[Cross-encoder]
    K -->|No| M[Expand parents]
    L --> M
    M --> N[Preserve matched passages and qualifiers]
    N --> O{Sufficient consistent evidence?}
    O -->|No| P[Bounded official AU web lookup]
    P -->|Verified evidence| Q[Generate cited claims]
    P -->|Unresolved| S
    O -->|Yes| Q
    Q --> R{Verify claims and citations}
    R -->|Verified| T[Cache eligible local answers]
    R -->|Gap| U[One repair and recheck]
    U -->|Verified| T
    U -->|Unresolved| S
    T --> Z
    S --> V{Explicit request or persistent issue?}
    V -->|No| H
    V -->|Yes| W{Confirm ticket?}
    W -->|Yes| X[Create once and report status]
    W -->|No| H
```

Apply provider fallback per model call. Never rerun a workflow to recover one failed call. Keep authorization, safety, financial evidence checks and ticket consent independent of the chosen model. The early validated cache path above is proposed for V3. V2 still classifies before returning a cached answer.

## Proposed targets

| Metric | V2 diagnostic baseline | V3 target |
| --- | ---: | ---: |
| Ingestion anchor coverage | 98.15% | ≥99% |
| PDF evidence coverage | 62.50% | ≥95% on expanded set |
| Recall@10 | 93.51% best | ≥96% |
| Hit@1 | 59.74% best | ≥75% |
| Final context coverage | 92.21% | ≥95% |
| Retrieved draft strict success | 96.03% | ≥97% |
| Live cited-answer coverage | 85.89% | ≥95% |
| Median response time | 8.18 s | ≤3 s |
| P95 response time | 27.90 s | ≤8 s |
| Technical failures | 3 after recovery | 0 on first pass |
| Model calls per turn | 3.60 | ≤3 |

The best retrieval scores came from different configurations. Require a single release configuration to meet targets together. Test in order of priority, first reliability and financial safety, then latency and dialogue, then evidence quality and finally release automation. Keep factual accuracy and privacy as independent gates throughout.
