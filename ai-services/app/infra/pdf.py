"""Markdown → PDF (pure Python, no system libraries).

Uses ``markdown`` for md→HTML, then ``fpdf2`` (``write_html``) for HTML→PDF. fpdf2
only depends on Pillow/fonttools (pure Python) → no pango/cairo, so it runs in a
slim container.

The DejaVu Sans font (full Vietnamese glyphs) is bundled in the repo and embedded
in the PDF, so Vietnamese candidate names / HR requirements render correctly — the
PDF's latin-1 core fonts would break on these characters.
"""

import logging
from pathlib import Path

import markdown as _markdown
from fpdf import FPDF

logger = logging.getLogger(__name__)

_FONT_DIR = Path(__file__).resolve().parent / "fonts"
_FONT = "DejaVu"


def _new_pdf(title: str) -> FPDF:
    pdf = FPDF()
    pdf.add_font(_FONT, "", str(_FONT_DIR / "DejaVuSans.ttf"))
    pdf.add_font(_FONT, "B", str(_FONT_DIR / "DejaVuSans-Bold.ttf"))
    pdf.add_font(_FONT, "I", str(_FONT_DIR / "DejaVuSans-Oblique.ttf"))
    pdf.add_font(_FONT, "BI", str(_FONT_DIR / "DejaVuSans-BoldOblique.ttf"))
    pdf.set_title(title)
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()
    pdf.set_font(_FONT, size=11)
    return pdf


def markdown_to_pdf(report_markdown: str, title: str = "Interview Evaluation Report") -> bytes:
    """Render a markdown report to PDF and return the bytes.

    Raises ``RuntimeError`` if fpdf2 cannot build the PDF.
    """
    html = _markdown.markdown(
        report_markdown,
        extensions=["tables", "fenced_code", "sane_lists", "nl2br"],
    )
    try:
        pdf = _new_pdf(title)
        pdf.write_html(html)
        return bytes(pdf.output())
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"PDF render failed: {exc}") from exc
