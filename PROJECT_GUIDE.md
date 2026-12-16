# AU Sahayak V2 — Project guide

See [RUNNER.md](RUNNER.md) for local startup, testing, builds and maintenance commands.

## PDF discovery and verification

The scraper finds document links. The backend verifies the files and extracts their content. A successful download alone does not qualify a document for retrieval.

### 1. Discover public documents

[fast_au_scraper.py](admin_scraper/fast_au_scraper.py) seeds the catalogue from existing records and collects links before cleaning each page. [pdf_discovery.py](admin_scraper/pdf_discovery.py) records which pages linked to each file and classifies the candidates.

A full sweep includes the homepage, public sitemap pages in multiple languages and direct sitemap PDF entries. It looks for links in anchors, embeds, objects, frames, data attributes and quoted CMS paths. It follows query-free public navigation on the same host within a 10,000-page budget. The standalone sweep can use a saved sitemap if live discovery fails. The managed dashboard reports a live discovery failure separately.

Discovery accepts HTTPS documents on `www.au.bank.in` and strips query strings and fragments. Documents that depend on query parameters need separate validation. Unlinked or blocked pages can leave gaps or stale links. A completed sweep cannot guarantee full coverage.

### 2. Select and stage files

The catalogue contains four decisions. `select` queues a candidate, `hold` flags historical material, `review` marks uncertain or conflicting scope, and `exclude` omits out-of-scope material. The classifier uses URL and label patterns. Pinned entries in `official_source_documents.json` take priority over discovered duplicates.

- **Standalone** — The scraper writes to `data/staging/raw/` by default. [browser_pdf.py](admin_scraper/browser_pdf.py) stages same-origin downloads through the scraper's Chrome tab. It rejects redirects, stops the batch on HTTP 403 or 429, and keeps cookies inside the browser. Files in `pdf_cache/browser/` are keyed by a hash of their URL and can be reused for 24 hours. The standalone queue can use HTTP for missing or expired copies.
- **Dashboard** — Web fallback reads page titles from `RAW_JSON_PATH` and URLs from the adjacent sitemap. These guide discovery only. [refresh.py](backend/app/ingestion/refresh.py) coordinates the active V2 snapshot, currently under `data/indexes/v2_cpu/raw/`. It calls the scraper directly and supplies [browser_reader.py](backend/app/ingestion/browser_reader.py) and [au-pdf-reader.mjs](frontend/scripts/au-pdf-reader.mjs) for browser downloads. The dashboard reports failures and skipped files. Both workflows enforce a 15,000,000-byte download limit.

### 3. Verify the content

[pdf_queue.py](backend/app/ingestion/pdf_queue.py) checks unattempted documents first, then the oldest checks. The normal freshness window is 24 hours. Removed entries and failed managed downloads can be retried earlier. Content hashes identify snapshots under `pdf_cache/discovered/` and prevent identical discovered files from being extracted twice during ingestion.

[pdf_extractor.py](backend/app/ingestion/pdf_extractor.py) reads text and tables and records extraction methods per page. Empty text, conflicting or future effective dates, and withdrawal notices can require review. English OCR is limited to the first 20 weak pages per file, at 180 DPI with a 12-megapixel limit per page. A single incomplete or OCR-dependent page holds the document for review. Pinned files require readable original text.

### 4. Decide what can enter the index

Only discovered snapshots marked `ready` are eligible for ingestion. A managed refresh can retain a previous verified copy and its original verification timestamp when a replacement fails, recording the error alongside it. Check `pdf_selection.json` and the dashboard's failure details.

A ready status describes extraction quality. Before release, compare editions across URLs and verify dates, conditions and table values against the original documents. Never use unverified OCR drafts as financial evidence.

## Finding your way around V2

| Location | Role |
| --- | --- |
| scripts/start.ps1 | Checks the selected index and launches FastAPI and Vite. |
| admin_scraper/ | Collects public pages and PDF candidates. |
| backend/app/main.py and api/ | Start services and handle session, admin and telemetry routes. |
| backend/app/graph/ and guardrails/ | Route each turn, plan evidence searches, verify claims and enforce privacy and consent. |
| backend/app/ingestion/ and retrieval/ | Build and search dense and sparse vectors, hydrate evidence and fetch public pages when needed. |
| backend/app/cache/ and support/ | Reuse eligible answers and group confirmed demo escalations. |
| backend/scripts/ | Reproduces the original V2 CPU build from its archived inputs. For normal ingestion, run `python -m app.ingestion.pipeline` from backend with the virtual environment active. |
| backend/tests/ | Holds the [future GitHub Actions checklist](backend/tests/README.md). |
| backend/evaluation/ | Holds the [V2 team plan](backend/evaluation/README.md#v2-team-plan) and future evaluation code. |
| frontend/src/ | main.tsx routes to the portal or Admin.tsx. The widget handles session state, streamed events and citation details. |
| frontend/scripts/ | Browser helpers for PDFs, sitemaps and public website fallback. |
| frontend/tests/browser.mjs | Exercises the running portal. Can trigger provider calls and write local test tickets. |
| data/ | See the [local data map](data/README.md). |

For setup use [RUNNER.md](RUNNER.md). See [FUTURE.md](FUTURE.md) for known limitations and follow-up work.
