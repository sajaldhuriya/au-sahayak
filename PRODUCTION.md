# AU Sahayak V2 production plan

**Status as of 17 December 2026** — `v2.0.0-rc.1` is frozen for private staging. Public release awaits verification. Steps 01–03 passed offline checks. Step 04 passed a local failover drill using both live providers. Step 05 passed offline cache checks. Step 06 passed locally with live DeepSeek routing and isolated demo tickets. Step 07 completed offline. Step 08 passed offline checks. Phase C Steps 19 and 20 passed isolated staff access and traffic controls. Step 21 passed local configuration checks. Step 22 passed local budget checks. Step 23 passed a local restore drill. Step 24 passed local health and recovery checks. Step 25 passed isolated privacy checks. Phase D Step 26 passed local repository checks. Step 27 records the finalized V2 source release as `v2.0.0`. Step 28 adds automated checks and a disabled-by-default deployment job. Next is Step 29. Staging and public deployment are separate milestones. EC2 restore is still pending. Use the [run instructions](RUNNER.md) and keep longer-term work in the [V3 roadmap](V3_ROADMAP.md).

## Current configuration

DeepSeek Flash (`deepseek-flash`) is primary. Groq (`openai/gpt-oss-120b`) is the backup. If neither provider can complete the safety check, return a safe response. Fail over only the failed model call. Never replay a ticket or other side effect.

The local configuration selects `LIVE_CHAT_PROVIDER=deepseek`, with `GROQ_FAILOVER_ENABLED` and `ANSWER_CACHE_ENABLED` enabled. The V2 collection is `au_bank_rag_v2`. Offline checks verified routing under simulated failure and scoped cache behavior. Local credentials worked for both providers. Repeat the consent and performance checks on the deployed site before opening public traffic.

## Final V2 hackathon deployment architecture

Run Docker Compose on one AWS EC2 instance in Mumbai. Keep Qdrant and PostgreSQL on the private Compose network. This avoids a separate network trip for each vector search. The actual Qdrant Cloud latency difference has not been measured. Oracle Cloud remains a future V3 option.

Keep AWS usage within a $10 budget. Target a 48–72 hour demo window. Before launch verify eligible credits, prices and storage costs, configure alerts and schedule shutdown. Budget alerts alone cannot cap spending. DeepSeek costs are separate. Before termination, save and verify matching Qdrant snapshots, PostgreSQL dumps, ingestion state and source files outside EC2. Remove unused billable resources after verifying the backups.

| Component | Plan |
| --- | --- |
| Frontend | Vercel with a same-origin API proxy. Confirm plan eligibility for the intended use. |
| Backend | FastAPI and LangGraph behind Caddy with HTTPS |
| Hosting | AWS EC2 m7i-flex.large, 2 vCPUs, 8 GiB RAM, 30 GB gp3, Ubuntu 24.04 LTS |
| Vector storage | Self-hosted Qdrant on a private network with persistent storage |
| Retrieval | Existing FastEmbed BGE and BM25 models with hybrid RRF. Evaluate selective MiniLM reranking. |
| Model routing | DeepSeek Flash first, Groq on provider failure |
| Knowledge storage | Migrate the matching V2 SQLite parent snapshot and ingestion state to PostgreSQL |
| Operational data | Production uses PostgreSQL for sessions, tickets and telemetry. Local development defaults to SQLite. |
| Answer cache | PostgreSQL in production with scope, expiry and revision-based invalidation |
| Observability and evaluation | Pydantic Logfire for operational traces and Langfuse for experiments |
| Source and delivery | GitHub and GitHub Actions |

## Release checklist

Mark a step complete after verifying its result. Prefer saved reports and offline checks before spending model credits.

### Phase A — Critical chatbot corrections

- [x] 01. Preserve financial comparison operators, amounts, dates, units and row conditions during sanitization. Test boundary values.
  - Offline checks passed for 18 threshold combinations and six cleaning cases. Replaying the same 154 provisional cases increased final evidence matches from 142 to 144 with no regressions. Both previously missing PDF matches returned. Three sanitization misses remain. This measures evidence retention only, pending human review.
  - Compare local context reports `20261216T170955060648Z` and `20261216T181650157945Z`. Cache policy v13 prevents reuse of older answers.
- [x] 02. Investigate identifier, amount and period mismatches and accepted drafts that turn into clarifications.
  - Saved Phase 5 traces showed six identifier, three amount and three period mismatch cases including one recovered retry. Four accepted drafts were changed by output validation. The traces omit draft text, so the corresponding saved Phase 4 examples are diagnostic proxies.
  - Writer v2.16 checks display safety before review and shares one retry across failure types. Contact instructions point to official citations. A unique adjacent heading can supply an exact product identifier. Shared currency pairs, comparison bounds and period variants are checked separately.
  - Offline checks passed for 22 claim cases and three simulated repair paths. On saved Phase 4 retrieved claims, amount flags fell from five to three. Nine identifier flags remain. Period flags rose from four to five because C105 omits daily scope in the quote. Five contact claims across four cases still need regeneration. Keep these checks strict.
  - Before release, repeat flagged cases in staging and verify the final answer and citations. Offline checks cannot measure the new writer's success rate.
- [x] 03. Resolve conflicting evidence by product, effective date and authority. Withhold unsupported conclusions.
  - Saved Phase 5 traces C035 and C036 showed a conflict followed by acceptance. C036 used cached web evidence with only two local passages retained. Those traces cannot establish whether the final decisions were correct.
  - Prompt v2.17 compares scope, applicable dates and governing terms. The graph keeps disputed passages across retries. Review requires quoted evidence of precedence after a conflict. Unresolved terms return a source disagreement message without disputed amounts or citations.
  - Offline verification passed 16 comparison checks, six simulated conflict flows, two ordinary answer paths and 25 Step 02 regressions. No live provider calls. Test both providers on the saved cases and independently labeled conflicting schedules before release. Product scope and authority still rely on model judgment. The date check handles explicit effective starts, not all natural-language validity windows.
- [x] 04. Verify live DeepSeek and Groq failover, recovery and safe behavior when both fail.
  - A simulated primary HTTP 429 triggered a real Groq safety decision on a synthetic greeting. After cooldown a live DeepSeek response confirmed recovery. Two runs used 26 DeepSeek tokens total. The first exact OK check failed. The second returned Pong to Ping. This confirms transport and routing only.
  - Offline checks covered 11 failure types, all six routing roles, cancellation, overlapping requests and recovery. Two chat API attempts during simulated dual outage returned safety_unavailable with no workflow invocation or ticket.
  - HTTP 402 now pauses the affected model. Empty replies trigger fallback. Look for provider.cooldown paused, provider.route fallback, then provider.cooldown recovered after a successful post-cooldown request. Confirm in staging with synthetic inputs before enabling public traffic.
- [x] 05. Verify cache accuracy, page and language isolation, sensitive-query exclusions, expiry and refresh invalidation.
  - Cache policy v14 excludes earlier answers. New entries start at zero hits. Only a selected, current answer increments the counter. Expiry and revision are rechecked after classification. Historical counters were left untouched.
  - Verified exact repeats, equivalent wording, changed intent, page, language and conversation isolation, financial and private exclusions, invalid citations, web fallback, disabled cache and database errors. Checked exact expiry, expiry during classification, manual clearing, concurrent refreshes, stale writes and a mid-turn refresh.
  - Temporary databases only. Tested the actual local BGE model and compiled LangGraph cache path with simulated model decisions and synthetic answers. No paid calls. Repeat the cache drill on the deployed workers before public traffic.
- [x] 06. Verify ticket routing, consent, decline, continuation and duplicate prevention using demo tickets.
  - Offline API and graph checks with simulated model decisions passed for explicit ticket consent, third-turn offers, refusal, continuation, retries and stale or unsolicited actions. Temporary storage only.
  - Fixed both offline failures. The model can offer support without an exact phrase match. Only a confirmed choice can create a demo ticket. The API and widget use `ticket_created` for success. Eight offline scenarios passed with two confirmed demo tickets and no duplicates. The patched Desktop project recorded all 16 concurrent same-category reports in one cluster and separated the other category.
  - One synthetic chat through the local FastAPI test client used live DeepSeek safety and routing (559 + 1,711 tokens, 1.51 seconds to offer). No ticket existed before consent. Confirmation and retries created one demo report with no additional model calls. The admin API moved it from open to in progress to resolved. Local BGE and temporary databases only. Browser and deployed-worker checks remain for staging.
- [x] 07. Compare selective MiniLM reranking with rewriting plus RRF on identical candidates.
  - Offline report `retrieval_selective_20261216T185114293934Z.json` covers 154 unapproved cases, including three with no candidates. All paired ranks matched the frozen baseline and MiniLM reports. No new LLM calls.
  - Rewrite plus RRF reached 93.51% Recall@10 and 0.6737 MRR@10. Reranking only when the first two records differed reached 92.21% and 0.6670 with 83 calls. Always reranking reached 92.21% and 0.6509 with 151 calls.
  - Prefer RRF alone for the next staging comparison. Selective reranking lost three top-ten hits and gained one. Hindi recall fell from 17/18 to 15/18. Confirm on approved labels and check parent context, page-aware scores and answer quality before changing live retrieval.
- [x] 08. Reduce redundant model calls, prompt size and latency while preserving evidence and safety checks.
  - Prompt v2.18 compacts structured inputs, caches static DeepSeek schemas, removes repeated review instructions and preserves the independent reviewer. No safety, grounding or conflict checks were skipped. Live MiniLM policy remains unchanged.
  - Standalone courtesy tests used two calls instead of three. Contextual replies kept generation. Continue can reuse the previous offer's screened English search, keeping fresh retrieval and diagnostic generation. The test needed one model call instead of two.
  - Reconstructed four prompts per example from 149 saved drafts using quoted evidence. Total input characters fell from 3,629,281 to 3,265,758 (10.0%). Warm schema preparation alone fell from 1.14 ms to under 0.01 ms per four schemas. No provider calls. These are offline measurements. Before rollout compare live latency, token usage and reviewed answers on matched cases in staging.

### Phase B — Production infrastructure

- [x] 09. Finalize the cloud provider and size the VM using measured CPU, memory and disk requirements.
  - Local V2 had 15,470 points, about 151 MiB of Qdrant storage and 558 MiB in the V2 index folder. The two-worker laptop benchmark peaked at 1,191 MiB backend memory. Bursts of 5 and 20 requests drained in 16.27 and 65.13 seconds respectively with simulated LLMs. Recheck concurrency and refresh load on EC2 before the demo. No infrastructure was provisioned during sizing.
- [x] 10. Prepare production environment variables, model settings, service endpoints and storage paths.
  - See [.env.production.example](.env.production.example) and the offline configuration check in [RUNNER.md](RUNNER.md). Actual secrets, public hostnames, connectivity and data migration remain deployment tasks.
- [x] 11. Create the backend Dockerfile with pinned dependencies and required browser tooling.
  - Built `au-sahayak-backend:v2-step11` locally. Offline checks passed for dense, sparse, reranking, OCR, Playwright, nodriver and API startup/shutdown. Health returned 503 as expected without Qdrant. Live crawling, provider calls and the connected stack remain untested.
  - Step 12 must apply [the browser profile](backend/chromium-seccomp.json) to the API container and preserve UID 10001. Retest on EC2. Keep Qdrant on a private network. Its client warns that the internal HTTP endpoint transmits the key without TLS.
- [x] 12. Create the production Docker Compose configuration for the API, Qdrant, proxy and operational database.
  - Validated [production Compose](compose.production.yaml) and started all four services locally with dummy credentials, isolated networks and no host ports. Verified PostgreSQL SELECT 1 from the API network, Qdrant authentication, readiness 503 to 200 with an empty test collection, local TLS, secure session creation, origin rejection and staff authentication. See [RUNNER.md](RUNNER.md).
  - Step 16 enables PostgreSQL for operational data. Knowledge stores still use SQLite. Public TLS, Vercel routing, EC2 networking, persistence, V2 data and live answers remain separate checks.
- [x] 13. Configure persistent volumes and verify data survives container replacement.
  - Verified all five Step 12 named volumes in an isolated Compose project through restart and full down/up. All four container IDs changed. A hybrid point and payload, SQLite session and ticket, raw file, PostgreSQL row, Caddy local CA and autosaved config survived both cycles. Internal health returned 200. No live V2 migration or EC2 disk recovery was performed.
- [x] 14. Prepare and verify the V2 Qdrant collection snapshot locally.
  - Qdrant 1.20.3 restored 15,470 unique points into an isolated container. Full ordered record hashes matched across IDs, 768-dimensional dense vectors, sparse indices and values, and payloads. The 157,531,648-byte archive matched Qdrant's SHA-256. See [RUNNER.md](RUNNER.md).
  - [ ] At deployment, transfer the verified snapshot together with the matching Step 15 parent and ingestion state revision. Recheck the archive hash, restore to an empty compatible target, then verify counts, schema, record hash and parent links before switching traffic.
- [x] 15. Rehearse the matching PostgreSQL knowledge migration and verify all child-to-parent links.
  - Restored all 3,547 parents, 3,627 ingestion rows and one cache publication row. Verified 15,470 children against the Step 14 snapshot with zero missing parents or stale references. Preserved 80 records with empty child lists.
  - [ ] Wire the knowledge stores to PostgreSQL, check refresh and cache revision handling and restore the matched pair on EC2 before cutover. Local SQLite remains active.
- [x] 16. Configure the operational database and test session, support and telemetry persistence.
  - Replaced the entire isolated Compose stack and verified the original HTTPS session cookie, paginated turns, resolved ticket, scoped cache hit count and telemetry. Temporary SQLite checks, a BGE paraphrase hit, and PostgreSQL outage and recovery checks also passed. The API uses the au_runtime role in the operations schema. No live customer records were copied.
  - Keep the V2 parent and ingestion SQLite files mounted until their runtime migration. Preserve the Step 15 export separately. If historical operational records are needed, plan and verify their import before cutover.
- [x] 17. Test incremental refresh for new, changed, removed and unchanged documents, including interrupted runs.
  - Verified using synthetic inputs, production-mode PostgreSQL cache, real local BGE and BM25 embeddings, isolated Qdrant and disposable SQLite parent and ingestion files. One addition, one edit, one deletion and one unchanged record generated two new embeddings. An unchanged retry generated zero.
  - Fixed orphaned records when input changes after an interrupted publication. Verified five process exits covering checkpoint reuse, interrupted vector and parent writes, and cache activation after commit. Cache fencing, stale write rejection, missing parent/vector repair and empty-input protection passed. This rehearsal did not exercise live crawling or EC2.

### Phase C — Security and reliability

- [x] 18. Configure HTTPS, trusted proxy handling and explicit allowed frontend origins.
  - Verified Caddy's 308 redirect, local TLS chain and hostname, HSTS, credentialed preflights, origin rejection on reads and writes, forwarded header handling, Secure cookies and CSRF. Verified local HTTP through Vite preview and Uvicorn with temporary SQLite data. Eight invalid production configurations failed preflight.
  - [ ] At deployment, verify public certificate renewal, EC2 ingress and Vercel forwarding of Origin, Sec-Fetch-Site, session cookies and CSRF headers. Keep ports 8000, 6333, 6334 and 5432 private.
- [x] 19. Secure the admin dashboard and restrict refresh and support operations to authorized staff.
  - The dashboard exchanges the existing key once for a 30-minute server session. The board, ticket, refresh, publication, ingestion, cache and telemetry routes require both the staff cookie and matching CSRF header. Verified denial after expiry and logout, temporary ticket resolution and simulated authorized refresh under local HTTP and simulated HTTPS.
  - V2 has one shared staff role and one API worker. Before wider deployment, add individual staff identities, MFA, audit attribution and shared revocation storage for multiple workers.
- [x] 20. Add request rate limits and concurrency limits for expensive operations.
  - Verified rolling quotas, shared legacy and widget chat limits, two active generation jobs, cancellation, failure cleanup, login throttling, separate polling and cooldown recovery locally. See RUNNER.md for thresholds.
  - [ ] Check effective client addresses through Vercel and Caddy and repeat the load test on EC2 before public release. Replace process-local counters before running multiple workers.
- [x] 21. Isolate staging and production secrets. Keep credentials out of source control, logs and frontend bundles.
  - Separate Compose projects, private files, strict preflight, limited browser environments and frontend build checks passed with synthetic deployment credentials. Use scripts/deploy.py as described in RUNNER.md.
  - [ ] Provision distinct credentials on each host, verify access permissions, rotate any previously shared credentials and check deployment logs before launch. No live staging or production credentials were provisioned locally.
- [x] 22. Configure application budgets, alerts and request limits. Review both providers' data handling terms.
  - Verified seven request, token and spend controls, concurrent admission, restart, midnight reset, error handling and mocked failover. The local staff board reported both providers. See RUNNER.md for limits and alert behavior.
  - [ ] Before real customer traffic, verify each account's billing limits, approved data processing terms, retention, transfer requirements and privacy notices. No provider console settings changed.
  - [DeepSeek Open Platform terms](https://cdn.deepseek.com/policies/en-US/deepseek-open-platform-terms-of-service.html) sections 3.3 and 5.5 require downstream privacy disclosure and a basis for processing. Do not assume zero retention. [Groq data controls](https://console.groq.com/docs/your-data) describe retained usage metadata and possible temporary inference logs for reliability and abuse monitoring for up to 30 days, subject to legal exceptions. Review zero data retention eligibility and enable it where required before release.
- [x] 23. Back up Qdrant, SQLite snapshots, ingestion state and operational data as compatible revisions.
  - Local V2 recovery set verified against unchanged sources. Seven SQLite files, 15,470 vector links, 3,547 parents and 3,627 ingestion records passed. The 80 ingestion records without children were preserved. Restored the PostgreSQL knowledge dump in a second isolated PostgreSQL 17 instance. See RUNNER.md for repeatable instructions.
  - [ ] At deployment, verify a native backup of the real PostgreSQL operations schema, roles and sequences. Schedule encrypted off-host backups and recovery drills before public traffic.
- [x] 24. Configure health checks, bounded recovery and alerts for provider and storage outages.
  - Local worker reported all five dependencies ready. Simulated outages, stale readings, failover, concurrent recovery and protected staff diagnostics passed. A temporary PostgreSQL 17 instance verified missing-table detection and recovery. No paid provider probes.
  - [ ] On EC2, connect private readiness and process logs to external monitoring. Check restart policy and alert delivery during a full worker or host outage before launch.
- [x] 25. Verify PII handling, log redaction, access restrictions and retention periods.
  - Tested 15 synthetic disclosures and seven ordinary banking inputs, blocked-turn persistence, owner boundaries, staff authorization, duplicate CSRF headers, replay and log redaction. Verified deletion, cascading expiry and retention in temporary SQLite and PostgreSQL 17 stores. See RUNNER.md.
  - [ ] Before real customers, approve the retention windows, notice and provider controls. Review historical logs, legacy records, ticket summaries, backups, host logs and external tracing separately. Confirm staff identities, audit and revocation policy. Pattern screening cannot guarantee identification of names, addresses or every obfuscated disclosure.

### Phase D — Deployment

- [x] 26. Review repository contents and exclude secrets, local databases, raw traces and generated artifacts.
  - Reviewed 156 candidate files and 271 historical Git blobs across seven commits. No private credential matches were detected. The project-specific Langfuse dashboard ID was removed from the current roadmap. Earlier history still contains this project identifier. Confirm project access and repository visibility before sharing.
  - Verified 35 exclusion paths, the four blank credential templates and required build inputs. A temporary source-only copy passed backend import and OpenAPI generation using the existing Python environment, offline npm ci and the frontend production build. No model calls, publication or live data changes.
  - Repeat the staged review in RUNNER.md immediately before making the release commit.
- [x] 27. Publish the approved V2 source on main with the annotated `v2.0.0` release tag.
- [x] 28. Configure GitHub Actions for offline checks, image builds and controlled deployment.
- [ ] 29. Deploy the backend and Qdrant to staging. Confirm private connectivity and collection health.
- [ ] 30. Deploy the frontend on Vercel.
- [ ] 31. Connect the frontend to the backend through the approved proxy.
- [ ] 32. Verify streaming, polling fallback, session continuity, secure cookies and CSRF handling.
- [ ] 33. Deploy the admin dashboard and verify refresh progress, failure reporting and support controls.

### Phase E — Production verification

- [ ] 34. Configure redacted Logfire traces for model calls, retrieval, cache, fallback and latency.
- [ ] 35. Configure Langfuse experiment tracking with separate staging and production labels.
- [ ] 36. Run a small end-to-end smoke evaluation with independently reviewed examples across languages.
- [ ] 37. Test concurrent chats, cold starts, interrupted streams and refresh under load.
- [ ] 38. Compare latency, token usage, model calls and hosting costs against the agreed limits.
- [ ] 39. Restore a backup and rehearse rollback of the app, index, parent data and cache revision.
- [ ] 40. Review release evidence, obtain approval and freeze the verified V2 production release.

## Proposed readiness targets

| Metric | Saved V2 baseline | V2 release target |
| --- | ---: | ---: |
| Median response latency | 8.18 s | ≤3 s |
| P95 response latency | 27.90 s | ≤8 s |
| Retrieval Recall@10 | 93.51% best | ≥95% |
| Cited-answer coverage | 140/163 (85.89%) | ≥95% |
| Technical failures | 179 safety outages initially, 3 remaining after retries | 0 on first pass |
| Average model calls per turn | 3.60 | ≤3 |
| Financial conditions corrupted during cleaning | Observed | 0 in reviewed test cases |

The baseline predates V2 cache and provider changes. The 205-turn live report combines original and recovery attempts. Of those turns, 178 still await semantic review. Citation coverage measures answer delivery with sources. It cannot establish factual accuracy. Verify all targets on one release configuration and report initial attempts separately from retries.

## Version plan

| Version | Purpose |
| --- | --- |
| `baseline-v1` | Original baseline |
| `baseline-v2` | Earlier V2 baseline |
| `v2.0.0-rc.1` | Frozen local candidate at commit `5b74eed` |
| `v2.0.0-rc.2` | Planned critical corrections and deployment preparation |
| `v2.0.0` | Planned verified production release |
| `v3.0.0` | Further retrieval, architecture and evaluation improvements |

Keep public traffic and real ticket submission disabled until the financial, privacy, reliability and consent checks pass. A successful staging demonstration alone is insufficient for a banking release.
