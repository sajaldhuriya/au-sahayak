# Backend CI plan for GitHub Actions

The Docker workflow runs `test_smoke.py` and the two PDF test modules offline. The remaining checklist describes future coverage. The previous 23 test files are available in Git under the baseline-v2 tag. To inspect their names, run `git ls-tree -r --name-only baseline-v2 -- backend/tests`.

## First pull request checks

Start with a small job for backend changes and pull requests targeting main. Give the workflow read-only repository access. Install dependencies in a clean environment, use synthetic inputs and temporary storage, and mock provider and browser calls. Keep private credentials, production databases and customer conversations out of CI.

- [ ] Verify imports, configuration and service health. A missing collection or unavailable Qdrant should return a useful failure status.
- [ ] Verify session ownership, expiry, admin access and cancellation. Reject unauthorized operations before they have side effects.
- [ ] Test privacy, urgent incidents and scope. Include ordinary banking questions that should pass. Check that blocked input and sensitive identifiers stay out of downstream requests, logs and traces.
- [ ] Check that every bank claim has supporting evidence. Reject fabricated quotes, mismatched amounts, units, dates and citations. Never display an unchecked draft when verification fails.
- [ ] Check ticket consent. A refusal, missing issue or blocked turn must not create a ticket. Retrying a confirmed request should not duplicate it.

## Add checks when the relevant component changes

| Area | Expected behavior |
| --- | --- |
| Conversations and routing | Preserve follow-ups, corrections and unresolved requests. Reset on topic changes. Search in English while respecting the selected reply language. Check English, Hindi and Hinglish. |
| HTML, PDFs and indexing | Preserve FAQ pairs and tables. Flag incomplete scans and stale downloads. Deduplicate unchanged records, replace edits, remove stale points and resume interrupted work. |
| Retrieval and web fallback | Check hybrid ranking, reranking, parent lookup and page context. Use approved sources, handle missing evidence and browser timeouts safely, and avoid unnecessary web searches. |
| Cache | Separate products, languages and page contexts. Reject near misses and stale answers after refresh. Test interrupted updates and concurrent reads. |
| Model failures | Simulate timeouts, rate limits, malformed outputs and unavailable models. Bound retries and preserve safety checks on every fallback. |
| Support and staff publishing | Group similar reports, separate unrelated ones and publish only reviewed resolutions without private text. |
| Observability | Record stage timings and token usage when available. Export failures should not interrupt answers. |

## Before release

- [ ] Once executable tests exist, run them from backend with `python -m pytest -q tests`. Treat zero collected tests as missing coverage. Publish a sanitized test summary and make passing checks required after they are reliable.
- [ ] Run API integration checks with a disposable Qdrant collection and temporary SQLite databases. Confirm cache invalidation and recovery after a failed write.
- [ ] Keep paid model calls, live website checks and full quality comparisons in a separate manually triggered workflow with an explicit budget. Follow the [team evaluation plan](../evaluation/README.md#v2-team-plan).
- [ ] Block release on a confirmed privacy leak, unauthorized ticket or unsupported material banking claim. Add a regression case for each verified failure.
