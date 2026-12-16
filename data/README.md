# Local data map

Only this guide belongs in Git under data/. Keep local files in place. The code relies on these paths.

| Location | Purpose | Handling |
| --- | --- | --- |
| indexes/v2_cpu/raw/ | V2 HTML corpus, sitemap, PDF selection, candidate metadata and hashed PDF cache | Rebuild input. Share only an approved public-source snapshot through a private channel. |
| indexes/v2_cpu/ | V2 parent database, ingestion state, answer cache, refresh history and pending embeddings | Keep aligned with the V2 Qdrant collection. Preserve checkpoints during recovery. |
| raw/ | Original source data and standalone scraper output | Separate from dashboard refresh. The historical CPU builder also reads this corpus. |
| qdrant_storage/ | Root Docker Compose storage for V1 | Never copy into an active V2 volume. |
| sqlite/ | Legacy database files plus default session, telemetry and support stores | Private operational state. Do not distribute. |
| evaluation/ | Draft cases, snapshots, stage results and run history | Keep outside ingestion. The historical CPU builder reads reports/step_2_live_471_01/eligible.json and its snapshots. |
| golden_eval/ | Legacy 5,000-row FAQ benchmark and reports | Template-derived diagnostic cases. Never use as answer evidence. |
| tessdata/ | Optional OCR model | Required for matching OCR behavior when applicable. |
| pdfs/ | Legacy local PDF location | Check historical consumers before removal. |

## Sharing a reproducible V2 input

For a new local build, agree on a dated source snapshot. Include the approved corpus, PDF selection and corresponding files under pdf_cache/discovered from the same V2 raw directory. Include the public sitemap and PDF candidate catalogue for web lookup and refresh. Review contents for sensitive information before transfer. Keep a checksum list and the extraction settings with the snapshot. The team must separately approve any evaluation sample.

Rebuilding from public sources does not reproduce staff-promoted resolutions, browser state, private tickets or live caches. Keep the release code tag and source snapshot identity together in every comparison. Do not delete older evaluation reports solely because their names look temporary.
