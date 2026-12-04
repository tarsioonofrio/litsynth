"""PDF validation: signature, opening, pages and extractable text."""
from pathlib import Path

import pymupdf

MIN_BYTES = 30_000
MIN_CHARS = 1_000


def validate_pdf(path: Path) -> tuple[bool, str]:
    data = path.read_bytes()
    if not data.startswith(b"%PDF"):
        return False, "no %PDF signature (probably HTML/login)"
    if len(data) < MIN_BYTES:
        return False, f"muito pequeno ({len(data)} bytes)"
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as e:  # noqa: BLE001
        return False, f"does not open: {e}"
    if doc.page_count < 1:
        return False, "0 pages"
    chars = sum(len(doc[i].get_text()) for i in range(min(doc.page_count, 5)))
    if chars < MIN_CHARS:
        return False, f"little extractable text ({chars} chars in the first pages; scanned?)"
    return True, f"{doc.page_count} pages"
