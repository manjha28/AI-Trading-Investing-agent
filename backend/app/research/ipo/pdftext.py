"""Text of a PDF, page by page, with pdfplumber (MIT licence). Pages are numbered from 1 as a reader sees them in a viewer."""
from __future__ import annotations

import io
import json
import logging
import os
import subprocess
import sys
import tempfile

logger = logging.getLogger(__name__)


class PdfUnreadable(ValueError):
    pass


def pages(content: bytes, *, max_pages: int | None = None) -> list[str]:
    try:
        import pdfplumber
    except ImportError as exc:  # pragma: no cover - pdfplumber is in requirements.txt
        raise PdfUnreadable("pdfplumber is not installed") from exc
    try:
        out: list[str] = []
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            for i, page in enumerate(pdf.pages):
                if max_pages is not None and i >= max_pages:
                    break
                try:
                    try:
                        text = page.dedupe_chars().extract_text()      # letters printed twice to fake bold type would otherwise read "RRIISSKK"
                    except Exception:  # noqa: BLE001 - fall back to the plain text of the page
                        text = page.extract_text()
                    out.append(text or "")
                except Exception:  # noqa: BLE001 - one broken page is recorded as empty, the rest are still read
                    logger.info("pdf_page_unreadable page=%d", i + 1)
                    out.append("")
                page.flush_cache()
        return out
    except PdfUnreadable:
        raise
    except Exception as exc:  # noqa: BLE001 - a corrupt or encrypted file
        raise PdfUnreadable(f"{type(exc).__name__}: {str(exc)[:120]}") from exc


ISOLATED_TIMEOUT_S = 45 * 60      # a 600-page offer document can take over 20 minutes on a busy server (Atomberg, 581 pages); past this the reading is stopped


def pages_isolated(content: bytes, *, timeout: float = ISOLATED_TIMEOUT_S) -> list[str]:
    """``pages`` run in a separate, lower-priority process, so reading a long offer document neither slows the app (the work holds Python's lock) nor, if it runs
    out of memory or is stopped, takes the app down with it: only this read fails, with a reason."""
    with tempfile.TemporaryDirectory(prefix="ipo-pdf-") as tmp:
        src = os.path.join(tmp, "doc.pdf")
        with open(src, "wb") as fh:
            fh.write(content)
        nice = (lambda: os.nice(10)) if hasattr(os, "nice") else None
        try:
            done = subprocess.run([sys.executable, os.path.abspath(__file__), src], capture_output=True, timeout=timeout, preexec_fn=nice, check=False)  # noqa: S603
        except subprocess.TimeoutExpired as exc:
            raise PdfUnreadable(f"reading the PDF took longer than {int(timeout // 60)} minutes and was stopped") from exc
        except OSError:
            return pages(content)                               # no separate process available here: read in this one
        if done.returncode != 0:
            killed = done.returncode < 0 or done.returncode == 137
            raise PdfUnreadable("the PDF reader ran out of memory or was stopped" if killed else (done.stderr.decode(errors="replace").strip().splitlines() or ["the PDF reader failed"])[-1][:200])
        try:
            out = json.loads(done.stdout)
        except ValueError as exc:
            raise PdfUnreadable("the PDF reader gave no readable result") from exc
        if not isinstance(out, list):
            raise PdfUnreadable(str(out.get("error") if isinstance(out, dict) else "the PDF reader failed")[:200])
        return [str(x) for x in out]


TEXT_DIR = "text"          # under the IPO raw folder: the page text of each offer document read, keyed by the PDF's SHA-256, so it can be looked at again


def text_path(raw_dir: str | os.PathLike[str], sha256: str) -> str:
    return os.path.join(str(raw_dir), TEXT_DIR, f"{sha256}.json")


def save_text(raw_dir: str | os.PathLike[str], sha256: str, pages_: list[str]) -> None:
    """Keeps the page text of a document read (best effort: a failure here never stops the reading)."""
    try:
        path = text_path(raw_dir, sha256)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(pages_, fh)
        os.replace(tmp, path)
    except OSError:
        logger.info("pdf_text_not_saved")


def load_text(raw_dir: str | os.PathLike[str], sha256: str) -> list[str] | None:
    try:
        with open(text_path(raw_dir, sha256), encoding="utf-8") as fh:
            out = json.load(fh)
    except (OSError, ValueError):
        return None
    return [str(x) for x in out] if isinstance(out, list) else None


if __name__ == "__main__":     # the separate process of pages_isolated: reads the file named and prints its pages as JSON
    with open(sys.argv[1], "rb") as fh:
        data = fh.read()
    try:
        result: object = pages(data)
    except PdfUnreadable as exc:
        result = {"error": str(exc)}
    sys.stdout.write(json.dumps(result))
