from __future__ import annotations

import pymupdf
import pytest

from stockintel.core.storage import Storage
from stockintel.documents.parse import (
    load_parsed,
    ocr_lines_to_text,
    parse_file,
    parse_html,
    parse_pdf,
    save_parsed,
)


def make_pdf(path, pages: list[str], *, image_page: int | None = None, encrypt: str | None = None):
    doc = pymupdf.open()
    for i, text in enumerate(pages, 1):
        page = doc.new_page()
        if i == image_page:
            # draw text into an image and place only the image on the page (a "scanned" page)
            src = pymupdf.open()
            sp = src.new_page(width=595, height=842)
            sp.insert_text((40, 120), text, fontsize=36)
            pix = sp.get_pixmap(dpi=100)
            page.insert_image(page.rect, pixmap=pix)
        else:
            page.insert_text((72, 72), text, fontsize=11)
    kw = {}
    if encrypt:
        kw = {"encryption": pymupdf.PDF_ENCRYPT_AES_256, "user_pw": encrypt, "owner_pw": encrypt + "x"}
    doc.save(str(path), **kw)
    return path


def test_text_pdf_pages_are_1_based(tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf", ["Board's Report for the year", "Independent Auditor's Report"])
    doc = parse_pdf(pdf, ocr=False)
    assert doc.meta["status"] == "parsed" and doc.parser == "pymupdf"
    assert [p.number for p in doc.pages] == [1, 2]
    assert "Auditor" in doc.pages[1].text and not doc.pages[0].is_scanned


def test_scanned_page_detected_and_ocr_engine_used(tmp_path):
    pdf = make_pdf(tmp_path / "s.pdf", ["Normal text page with enough characters to count.", "SCANNED TEXT"], image_page=2)
    calls = []

    def engine(img):
        calls.append(img.shape)
        return "Recognised text from the image"

    doc = parse_pdf(pdf, ocr_engine=engine)
    assert doc.meta["scanned_pages"] == [2] and doc.meta["ocr_pages"] == [2]
    assert doc.pages[1].is_scanned and doc.pages[1].text == "Recognised text from the image"
    assert doc.parser == "pymupdf+ocr" and len(calls) == 1 and calls[0][2] == 3


def test_scanned_without_ocr_is_marked(tmp_path):
    pdf = make_pdf(tmp_path / "s.pdf", ["SCANNED"], image_page=1)
    doc = parse_pdf(pdf, ocr=False)
    assert doc.meta["status"] == "ocr_needed" and doc.meta["ocr_missing_pages"] == [1]


def test_real_rapidocr_reads_image_page(tmp_path):
    pytest.importorskip("rapidocr_onnxruntime")
    pdf = make_pdf(tmp_path / "s.pdf", ["ANNUAL REPORT 2025"], image_page=1)
    doc = parse_pdf(pdf)
    assert "ANNUAL" in doc.pages[0].text.upper() and doc.meta["ocr_pages"] == [1]


def test_encrypted_and_broken_pdfs_do_not_raise(tmp_path):
    enc = make_pdf(tmp_path / "e.pdf", ["secret"], encrypt="pw")
    doc = parse_pdf(enc)
    assert doc.meta["status"] == "failed" and "encrypted" in doc.meta["error"]
    assert parse_pdf(enc, options=None, ocr=False).pages == []
    broken = tmp_path / "b.pdf"
    broken.write_bytes(b"%PDF-1.7\n garbage garbage")
    doc2 = parse_pdf(broken)
    assert doc2.meta["status"] == "failed" or doc2.pages == [] or all(not p.text for p in doc2.pages)
    missing = parse_pdf(tmp_path / "missing.pdf")
    assert missing.meta["status"] == "failed"


def test_deep_path_uses_docling_runner(tmp_path):
    pdf = make_pdf(tmp_path / "d.pdf", ["Balance sheet page text", "Notes page"])
    doc = parse_pdf(pdf, deep=True, docling_runner=lambda path, pages, t: {1: "| Particulars | 2026 |\n|---|---|\n| Total assets | 100 |"})
    assert doc.parser == "docling" and doc.pages[0].text.startswith("| Particulars")
    assert doc.meta["deep"]["pages_replaced"] == 1 and doc.pages[1].text == "Notes page"

    def boom(path, pages, t):
        raise TimeoutError("too slow")

    doc2 = parse_pdf(pdf, deep=True, docling_runner=boom)
    assert doc2.parser == "pymupdf" and "too slow" in doc2.meta["deep"]["error"]


def test_html_text_and_storage_roundtrip(tmp_path):
    h = parse_html("<html><script>x=1</script><body><h1>Rating Rationale</h1><p>CRISIL A+/Stable</p></body></html>")
    assert "Rating Rationale" in h.pages[0].text and "x=1" not in h.pages[0].text
    f = tmp_path / "x.txt"
    f.write_text("plain text", encoding="utf-8")
    assert parse_file(f).pages[0].text == "plain text"
    pdf = make_pdf(tmp_path / "s.pdf", ["page one text here", "SCAN"], image_page=2)
    doc = parse_pdf(pdf, ocr_engine=lambda img: "ocr text")
    path = save_parsed(doc, company_key="INE0DOCS0001", doc_type="annual_report", sha256="ab" * 32, storage=Storage(tmp_path))
    back = load_parsed(path)
    assert [p.text for p in back.pages] == [p.text for p in doc.pages] and back.pages[1].is_scanned
    assert Storage.load_pages(path)[0] == "page one text here"


def test_ocr_line_grouping():
    boxes = [
        [[[100, 10], [150, 10], [150, 30], [100, 30]], "world", 0.9],
        [[[10, 12], [90, 12], [90, 32], [10, 32]], "Hello", 0.9],
        [[[10, 60], [90, 60], [90, 80], [10, 80]], "Next", 0.9],
    ]
    assert ocr_lines_to_text(boxes) == "Hello world\nNext"
