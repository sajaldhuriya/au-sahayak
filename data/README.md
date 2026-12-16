# Local data map

Only this guide belongs in Git under data/. Keep local files in place. The code relies on these paths.

| Location | Purpose | Handling |
| --- | --- | --- |
| indexes/v2_cpu/raw/ | V2 HTML corpus and sitemap shared by dashboard refresh and web discovery, PDF selection, candidate metadata and hashed PDF cache | Rebuild input. Share only an approved public-source snapshot through a private channel. |
| indexes/v2_cpu/ | V2 parent database, ingestion state, answer cache, refresh history and pending embeddings | Keep aligned with the V2 Qdrant collection. Preserve checkpoints during recovery. |
| staging/raw/ | Standalone scraper output, created on demand | Kept separate from the V2 refresh and live web fallback. |
| qdrant_storage/ | Root Docker Compose storage for V1 | Never copy into an active V2 volume. |
| sqlite/ | Legacy database files plus default session, telemetry and support stores | Private operational state. Do not distribute. |
| evaluation/ | All new V2 datasets, evidence and run results | Version reviewed datasets here. Keep separate from ingestion. |
| indexes/v2_cpu/build_inputs/ | Original CPU builder inputs only | Verified source pair, checksums, manifest and 314 original PDF snapshots. Keep separate from dashboard refresh. |
| golden_eval/ | Legacy 5,000-row FAQ benchmark and reports | Template-derived diagnostic cases. Never use as answer evidence. |
| tessdata/ | Optional OCR model | Required for matching OCR behavior when applicable. |
| pdfs/ | Legacy local PDF location | Check historical consumers before removal. |

## Sharing a reproducible V2 input

For a new local build, agree on a dated source snapshot. Include the approved corpus, PDF selection and corresponding files under pdf_cache/discovered from the same V2 raw directory. Include the public sitemap and PDF candidate catalogue for web lookup and refresh. Review contents for sensitive information before transfer. Keep a checksum list and the extraction settings with the snapshot. The team must separately approve any evaluation sample.

Rebuilding from public sources does not reproduce staff-promoted resolutions, browser state, private tickets or live caches. Keep the release code tag and source snapshot identity together in every comparison. Do not delete older evaluation reports solely because their names look temporary.
