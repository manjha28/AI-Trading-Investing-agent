"""Text of a PDF, page by page, with pdfplumber (MIT licence). Pages are numbered from 1 as a reader sees them in a viewer."""
from __future__ import annotations

import io
import logging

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
