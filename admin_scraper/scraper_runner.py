import asyncio
import logging
import subprocess
import sys
from pathlib import Path

from admin_scraper.fast_au_scraper import run_scrape_cycle

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INGESTION_SCRIPT = PROJECT_ROOT / "backend" / "scripts" / "run_ingestion.py"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("admin_scraper")


async def refresh_and_ingest(trigger_ingestion: bool = True) -> dict:
    """Runs the incremental scraper and optionally triggers delta vector ingestion."""
    logger.info("Starting AU Bank incremental sitemap scrape...")
    await run_scrape_cycle()
    logger.info("Scrape complete. Output saved to data/raw/au_bank_rag_clean.json.")

    if trigger_ingestion:
        logger.info("Triggering incremental RAG ingestion pipeline...")
        venv = PROJECT_ROOT / "backend" / ".venv"
        backend_python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        executable = backend_python if backend_python.is_file() else sys.executable
        subprocess.run([str(executable), str(INGESTION_SCRIPT)], check=True)
        logger.info("Vector ingestion sync complete.")

    return {"status": "completed", "output_file": "data/raw/au_bank_rag_clean.json"}


if __name__ == "__main__":
    asyncio.run(refresh_and_ingest(trigger_ingestion=True))