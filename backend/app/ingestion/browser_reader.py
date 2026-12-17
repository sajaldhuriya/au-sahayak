"""Read public AU PDFs in one disposable browser per refresh."""

import base64
import json
import subprocess
import threading

from app.config import browser_environment, settings
from app.ingestion.pdf_extractor import MAX_BYTES


class PDFReadError(ValueError):
    pass


class BrowserReader:
    def __init__(self, interactive):
        self.interactive = interactive
        self.proc = None
        self.disabled = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.proc:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            finally:
                self.proc.stdout.close()

    def fetch(self, _, url):
        if self.disabled:
            raise PDFReadError(self.disabled)
        first = self.proc is None
        try:
            if first:
                args = [
                    "node",
                    str(settings.PROJECT_ROOT / "frontend/scripts/au-pdf-reader.mjs"),
                ]
                if self.interactive:
                    args.append("--interactive")
                self.proc = subprocess.Popen(
                    args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=browser_environment()
                )
            timer = threading.Timer(215 if first else 45, self.proc.kill)
            timer.start()
            try:
                self.proc.stdin.write((url + "\n").encode())
                self.proc.stdin.flush()
                line = self.proc.stdout.readline(MAX_BYTES * 4 // 3 + 1024)
            finally:
                timer.cancel()
            result = json.loads(line)
        except (OSError, ValueError) as exc:
            self.disabled = "PDF browser stopped or timed out. Retry the refresh."
            raise PDFReadError(self.disabled) from exc
        error = result.get("error")
        if error:
            if error in (
                "HTTP 403",
                "HTTP 429",
                "Browser or AU verification unavailable",
            ):
                self.disabled = f"Skipped after {error}. Retry later."
            raise PDFReadError(error)
        data = base64.b64decode(result["pdf"], validate=True)
        if (
            len(data) > MAX_BYTES
            or not data.startswith(b"%PDF-")
            or b"%%EOF" not in data[-4096:]
        ):
            raise PDFReadError("Incomplete or oversized PDF")
        return data
