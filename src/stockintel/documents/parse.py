"""PDF (and simple HTML/text) parsing with 1-based page numbers.

* PyMuPDF text per page (fast; keeps the page order of the PDF).
* Scanned-page detection: few characters on a page that is covered by an image (or has only
  vector drawings), or a broken text layer (mostly replacement / private-use characters).
* OCR of scanned pages with RapidOCR (CPU, models inside the wheel), with a page and time budget.
* Optional Docling path (``deep=True``): layout and tables as Markdown for selected pages,
  CPU only, time-limited. Docling downloads its layout models on first use.
* Encrypted or broken PDFs never raise: the result has ``meta["status"] = "failed"`` and an error.

``parse_pdf`` returns ``contracts.ParsedDocument``. ``save_parsed`` / ``load_parsed`` store and
read the page texts with ``Storage.save_pages`` (gzip JSON, index 0 = page 1).
"""

from __future__ import annotations

import gzip
import json
import re
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from stockintel.core.contracts import ParsedDocument, ParsedPage, ParseStatus
from stockintel.core.logging import get_logger
from stockintel.core.storage import Storage

log = get_logger(__name__)

PARSER_PYMUPDF = "pymupdf"
PARSER_OCR = "pymupdf+ocr"
PARSER_DOCLING = "docling"


@dataclass(frozen=True)
class ParseOptions:
    ocr: bool = True
    ocr_dpi: int = 200
    min_chars: int = 40  # fewer non-space characters than this = "low text" page
    image_cover: float = 0.30  # images must cover this share of a low-text page to call it scanned
    ocr_max_pages: int = 400
    ocr_time_budget_s: float = 1800.0
    deep: bool = False
    deep_pages: tuple[int, ...] | None = None  # None = all pages (Docling)
    deep_timeout_s: float = 600.0
    password: str | None = None
    max_outline_entries: int = 400


class OcrEngine(Protocol):
    def __call__(self, image: Any) -> str: ...


# --------------------------------------------------------------------------- OCR


class RapidOcrEngine:
    """RapidOCR (onnxruntime, CPU). Loaded on first use (import takes a few seconds)."""

    def __init__(self) -> None:
        self._engine: Any = None

    def _load(self) -> Any:
        if self._engine is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except ImportError as exc:  # pragma: no cover - depends on the environment
                raise RuntimeError("OCR needs the 'rapidocr-onnxruntime' package (extra 'docs')") from exc
            self._engine = RapidOCR()
        return self._engine

    def __call__(self, image: Any) -> str:
        result, _ = self._load()(image)
        return ocr_lines_to_text(result or [])


def ocr_lines_to_text(result: Sequence[Sequence[Any]]) -> str:
    """Join OCR boxes ([box, text, score]) into lines: top-to-bottom, then left-to-right."""
    items = []
    for entry in result:
        box, text = entry[0], str(entry[1]).strip()
        if not text:
            continue
        ys = [float(p[1]) for p in box]
        xs = [float(p[0]) for p in box]
        items.append(((min(ys) + max(ys)) / 2, min(xs), max(ys) - min(ys), text))
    if not items:
        return ""
    items.sort(key=lambda t: (t[0], t[1]))
    heights = sorted(h for _, _, h, _ in items)
    tol = max(4.0, heights[len(heights) // 2] * 0.5)
    lines: list[list[tuple[float, float, float, str]]] = []
    for it in items:
        if lines and abs(it[0] - lines[-1][0][0]) <= tol:
            lines[-1].append(it)
        else:
            lines.append([it])
    return "\n".join(" ".join(t for _, _, _, t in sorted(line, key=lambda i: i[1])) for line in lines)


_DEFAULT_OCR: RapidOcrEngine | None = None


def default_ocr_engine() -> RapidOcrEngine:
    global _DEFAULT_OCR
    if _DEFAULT_OCR is None:
        _DEFAULT_OCR = RapidOcrEngine()
    return _DEFAULT_OCR


def _page_image(page: Any, dpi: int) -> Any:
    import numpy as np

    pix = page.get_pixmap(dpi=dpi, alpha=False)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n >= 3:
        img = img[:, :, :3][:, :, ::-1]  # RGB -> BGR (OpenCV order)
    return np.ascontiguousarray(img)


# --------------------------------------------------------------------------- page checks

_BAD_CHARS = re.compile(r"[�-\x00-\x08\x0b\x0c\x0e-\x1f]")


def text_chars(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


def garbled_ratio(text: str) -> float:
    """Share of replacement / private-use / control characters (broken font encoding)."""
    stripped = re.sub(r"\s+", "", text or "")
    if not stripped:
        return 0.0
    return len(_BAD_CHARS.findall(stripped)) / len(stripped)


def _image_cover(page: Any) -> float:
    try:
        area = abs(page.rect)
        if not area:
            return 0.0
        covered = 0.0
        for info in page.get_image_info():
            bbox = info.get("bbox")
            if not bbox:
                continue
            x0, y0, x1, y1 = bbox
            r = page.rect
            w = max(0.0, min(x1, r.x1) - max(x0, r.x0))
            h = max(0.0, min(y1, r.y1) - max(y0, r.y0))
            covered += w * h
        return min(1.0, covered / area)
    except Exception:  # noqa: BLE001 - a broken image must not stop parsing
        return 0.0


def _many_drawings(page: Any, limit: int = 300) -> bool:
    """Text drawn as vector outlines has no text layer but many path items."""
    try:
        return len(page.get_cdrawings()) >= limit
    except Exception:  # noqa: BLE001
        return False


def needs_ocr(page: Any, text: str, opts: ParseOptions) -> bool:
    n = text_chars(text)
    if n and garbled_ratio(text) > 0.3:
        return True
    if n >= opts.min_chars:
        return False
    cover = _image_cover(page)
    if cover >= opts.image_cover:
        return True
    return n == 0 and _many_drawings(page)


def clean_page_text(text: str) -> str:
    """Light clean-up that keeps line breaks (sections and evidence need them)."""
    text = unicodedata.normalize("NFC", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    lines = [ln.rstrip() for ln in text.split("\n")]
    out = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


# --------------------------------------------------------------------------- main entry


def _failed(parser: str, error: str, **meta: Any) -> ParsedDocument:
    return ParsedDocument(pages=[], parser=parser, meta={"status": ParseStatus.FAILED.value, "error": error, **meta})


def parse_pdf(
    path: Path | str,
    deep: bool = False,
    *,
    ocr: bool = True,
    options: ParseOptions | None = None,
    ocr_engine: OcrEngine | None = None,
    docling_runner: Callable[[Path, list[int], float], dict[int, str]] | None = None,
) -> ParsedDocument:
    """Parse a PDF into pages. Never raises for bad PDFs (see ``meta['status']``)."""
    import pymupdf

    opts = options or ParseOptions(ocr=ocr, deep=deep)
    if deep and not opts.deep:
        opts = ParseOptions(**{**opts.__dict__, "deep": True})
    path = Path(path)
    started = time.monotonic()
    timings: dict[str, float] = {}
    errors: list[str] = []
    try:
        doc = pymupdf.open(path)
    except Exception as exc:  # noqa: BLE001 - PyMuPDF raises several types
        return _failed(PARSER_PYMUPDF, f"cannot open PDF: {type(exc).__name__}: {exc}")
    try:
        encrypted = bool(doc.is_encrypted)
        if doc.needs_pass:
            if not doc.authenticate(opts.password or ""):
                return _failed(PARSER_PYMUPDF, "PDF is encrypted and needs a password", encrypted=True)
        meta: dict[str, Any] = {
            "page_count": doc.page_count,
            "encrypted": encrypted,
            "pdf_meta": {k: (doc.metadata or {}).get(k) for k in ("title", "author", "creator", "producer")},
        }
        try:
            meta["outline"] = [[lvl, str(title)[:200], pno] for lvl, title, pno, *_ in doc.get_toc(simple=True)][
                : opts.max_outline_entries
            ]
        except Exception:  # noqa: BLE001
            meta["outline"] = []

        texts: list[str] = []
        scanned: list[int] = []
        for i in range(doc.page_count):
            try:
                page = doc.load_page(i)
                text = clean_page_text(page.get_text("text"))
                if needs_ocr(page, text, opts):
                    scanned.append(i + 1)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"page {i + 1}: {type(exc).__name__}: {exc}")
                text = ""
            texts.append(text)
        timings["text_s"] = round(time.monotonic() - started, 3)

        ocr_done: list[int] = []
        ocr_failed: list[int] = []
        if scanned and opts.ocr:
            t0 = time.monotonic()
            engine = ocr_engine or default_ocr_engine()
            for pno in scanned:
                if len(ocr_done) >= opts.ocr_max_pages or time.monotonic() - t0 > opts.ocr_time_budget_s:
                    ocr_failed.append(pno)
                    continue
                try:
                    ocr_text = clean_page_text(engine(_page_image(doc.load_page(pno - 1), opts.ocr_dpi)))
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"OCR page {pno}: {type(exc).__name__}: {exc}")
                    ocr_failed.append(pno)
                    continue
                if text_chars(ocr_text) > text_chars(texts[pno - 1]):
                    texts[pno - 1] = ocr_text
                ocr_done.append(pno)
            timings["ocr_s"] = round(time.monotonic() - t0, 3)
        elif scanned:
            ocr_failed = list(scanned)

        parser = PARSER_OCR if ocr_done else PARSER_PYMUPDF
        deep_info: dict[str, Any] = {}
        if opts.deep:
            t0 = time.monotonic()
            wanted = list(opts.deep_pages or range(1, doc.page_count + 1))
            wanted = [p for p in wanted if 1 <= p <= doc.page_count]
            runner = docling_runner or run_docling
            try:
                md_pages = runner(path, wanted, opts.deep_timeout_s)
                replaced = []
                for pno, md in md_pages.items():
                    if 1 <= pno <= len(texts) and text_chars(md) >= max(20, text_chars(texts[pno - 1]) // 3):
                        texts[pno - 1] = md.strip()
                        replaced.append(pno)
                deep_info = {"pages_requested": len(wanted), "pages_replaced": len(replaced)}
                if replaced:
                    parser = PARSER_DOCLING
            except Exception as exc:  # noqa: BLE001 - deep parse is optional
                deep_info = {"error": f"{type(exc).__name__}: {exc}"}
                log.warning("Docling failed on %s: %s", path.name, exc)
            timings["deep_s"] = round(time.monotonic() - t0, 3)
            meta["deep"] = deep_info

        pages = [
            ParsedPage(number=i + 1, text=t, is_scanned=(i + 1) in scanned) for i, t in enumerate(texts)
        ]
        if not pages:
            status = ParseStatus.FAILED
        elif ocr_failed and len(ocr_failed) >= max(1, len(pages) // 2):
            status = ParseStatus.OCR_NEEDED
        else:
            status = ParseStatus.PARSED
        timings["total_s"] = round(time.monotonic() - started, 3)
        meta.update(
            {
                "status": status.value,
                "scanned_pages": scanned,
                "ocr_pages": ocr_done,
                "ocr_missing_pages": ocr_failed,
                "timings": timings,
            }
        )
        if errors:
            meta["errors"] = errors[:50]
        return ParsedDocument(pages=pages, parser=parser, meta=meta)
    except Exception as exc:  # noqa: BLE001 - never let one broken PDF stop a batch
        log.exception("Parsing failed for %s", path)
        return _failed(PARSER_PYMUPDF, f"{type(exc).__name__}: {exc}")
    finally:
        doc.close()


# --------------------------------------------------------------------------- Docling (optional)


def run_docling(path: Path, page_numbers: list[int], timeout_s: float) -> dict[int, str]:
    """Convert pages with Docling (layout + tables, no OCR) and return Markdown per page.

    CPU only and slow (several seconds per page): use it for selected pages (for example the
    financial statements) of deep-tier companies. Docling downloads its models on first use.
    """
    if not page_numbers:
        return {}
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    opts = PdfPipelineOptions()
    opts.do_ocr = False
    opts.do_table_structure = True
    opts.document_timeout = float(timeout_s)
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
    lo, hi = min(page_numbers), max(page_numbers)
    result = converter.convert(str(path), page_range=(lo, hi), raises_on_error=False)
    document = result.document
    out: dict[int, str] = {}
    for pno in page_numbers:
        try:
            md = document.export_to_markdown(page_no=pno)
        except Exception:  # noqa: BLE001
            continue
        if md and md.strip():
            out[pno] = md
    return out


# --------------------------------------------------------------------------- other formats


def parse_text(text: str, parser: str = "text") -> ParsedDocument:
    """A plain text as a one-page document."""
    cleaned = clean_page_text(text)
    return ParsedDocument(
        pages=[ParsedPage(number=1, text=cleaned)],
        parser=parser,
        meta={"status": ParseStatus.PARSED.value if cleaned else ParseStatus.FAILED.value, "scanned_pages": []},
    )


def parse_html(html: str | bytes) -> ParsedDocument:
    """Visible text of an HTML page (for example a rating rationale on a CRA website)."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "header", "footer", "nav"]):
        tag.decompose()
    return parse_text(soup.get_text("\n"), parser="html")


def parse_file(path: Path | str, *, deep: bool = False, ocr: bool = True) -> ParsedDocument:
    """Parse by file type: PDF, HTML or text. Other types return status ``skipped``."""
    path = Path(path)
    head = path.read_bytes()[:1024] if path.exists() else b""
    suffix = path.suffix.lower()
    if head.startswith(b"%PDF") or suffix == ".pdf":
        return parse_pdf(path, deep=deep, ocr=ocr)
    if suffix in (".html", ".htm") or b"<html" in head.lower():
        return parse_html(path.read_bytes())
    if suffix in (".txt", ".md"):
        return parse_text(path.read_text(encoding="utf-8", errors="replace"))
    return ParsedDocument(pages=[], parser="none", meta={"status": ParseStatus.SKIPPED.value, "error": f"type {suffix}"})


# --------------------------------------------------------------------------- storage


def save_parsed(
    parsed: ParsedDocument, *, company_key: str, doc_type: str, sha256: str, storage: Storage | None = None
) -> Path:
    """Store page texts with ``Storage.save_pages`` (meta keeps the scanned pages etc.)."""
    storage = storage or Storage()
    meta = {
        "parser": parsed.parser,
        "scanned_pages": [p.number for p in parsed.pages if p.is_scanned],
        **{k: v for k, v in parsed.meta.items() if k in ("status", "ocr_pages", "outline", "page_count")},
    }
    return storage.save_pages(
        [p.text for p in parsed.pages], company_key=company_key, doc_type=doc_type, sha256=sha256, meta=meta
    )


def load_parsed(path: Path | str) -> ParsedDocument:
    """Read a file written by ``save_parsed`` back into a ParsedDocument."""
    with gzip.open(path, "rb") as fh:
        payload = json.loads(fh.read().decode("utf-8"))
    meta = payload.get("meta") or {}
    scanned = set(meta.get("scanned_pages") or [])
    pages = [ParsedPage(number=i + 1, text=t, is_scanned=(i + 1) in scanned) for i, t in enumerate(payload["pages"])]
    return ParsedDocument(pages=pages, parser=str(meta.get("parser") or "stored"), meta=meta)
