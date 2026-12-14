"""Run the same ingestion command used by the backend module."""
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.ingestion.pipeline import main

    main()
