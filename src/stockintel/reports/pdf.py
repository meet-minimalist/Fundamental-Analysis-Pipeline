"""Markdown -> HTML (markdown-it-py) -> PDF (PyMuPDF Story API). A4, simple CSS, page numbers.

No browser is needed (the plan's Playwright/Chromium route needs a browser download).
"""

from __future__ import annotations

import html as _html
import io
import re
from pathlib import Path

import pymupdf
from markdown_it import MarkdownIt

A4 = pymupdf.paper_rect("a4")
MARGIN_X, MARGIN_TOP, MARGIN_BOTTOM = 40, 42, 52

CSS = """
body { font-family: sans-serif; font-size: 9pt; line-height: 1.3; color: #222; }
h1 { font-size: 16pt; margin: 0 0 6px 0; color: #12355b; }
h2 { font-size: 12pt; margin: 12px 0 4px 0; color: #12355b; border-bottom: 1px solid #12355b; }
h3 { font-size: 10pt; margin: 8px 0 3px 0; }
p { margin: 3px 0 5px 0; }
ul { margin: 2px 0 6px 14px; padding: 0; }
li { margin: 1px 0; }
table { border-collapse: collapse; margin: 4px 0 8px 0; width: 100%; }
th { background-color: #e8eef5; font-weight: bold; text-align: left; font-size: 8pt; padding: 2px 3px; border: 1px solid #999; }
td { font-size: 8pt; padding: 2px 3px; border: 1px solid #bbb; }
code { font-family: monospace; font-size: 8pt; }
hr { margin: 8px 0; }
em { color: #555; }
"""

_NON_LATIN = re.compile(r"[^\x09\x0a\x0d\x20-\x7e\xa0-\xff]")
_REPLACE = {"–": "-", "—": "-", "‘": "'", "’": "'", "“": '"', "”": '"',
            "₹": "INR ", "…": "...", "•": "-", " ": " ", "→": "->"}


def _plain(text: str) -> str:
    """Replace characters the built-in PDF fonts cannot show."""
    for a, b in _REPLACE.items():
        text = text.replace(a, b)
    return _NON_LATIN.sub("?", text)


def markdown_to_html(md: str, title: str = "Report") -> str:
    parser = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False}).enable("table")
    body = parser.render(_plain(md))
    return f"<html><head><title>{_html.escape(title)}</title></head><body>{body}</body></html>"


def html_to_pdf(html: str, path: Path, *, footer: str = "Personal research tool. Not investment advice.") -> int:
    """Write the PDF; returns the page count."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    story = pymupdf.Story(html=html, user_css=CSS)
    where = pymupdf.Rect(A4.x0 + MARGIN_X, A4.y0 + MARGIN_TOP, A4.x1 - MARGIN_X, A4.y1 - MARGIN_BOTTOM)
    writer = pymupdf.DocumentWriter(buf)
    more = 1
    pages = 0
    while more:
        dev = writer.begin_page(A4)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
        pages += 1
        if pages > 500:  # safety: content that never fits
            break
    writer.close()
    doc = pymupdf.open("pdf", buf.getvalue())
    n = doc.page_count
    for i, page in enumerate(doc, start=1):
        y = A4.y1 - 26
        page.insert_text((MARGIN_X, y), _plain(footer)[:110], fontsize=7, fontname="helv", color=(0.4, 0.4, 0.4))
        label = f"Page {i} of {n}"
        page.insert_text((A4.x1 - MARGIN_X - pymupdf.get_text_length(label, "helv", 7), y), label, fontsize=7,
                         fontname="helv", color=(0.4, 0.4, 0.4))
    data = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    path.write_bytes(data)
    return n


def markdown_to_pdf(md: str, path: Path, title: str = "Report") -> int:
    return html_to_pdf(markdown_to_html(md, title), path)
