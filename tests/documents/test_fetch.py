from __future__ import annotations

import io
import zipfile
from datetime import date

import httpx
import pymupdf
import pytest

from stockintel.core import http as h
from stockintel.core.contracts import FilingRef
from stockintel.core.http import HttpClient
from stockintel.core.storage import Storage
from stockintel.documents.fetch import (
    DiskFullError,
    IncompleteFile,
    detect_ext,
    fetch_filing,
    keep_raw_policy,
    pdf_is_complete,
    source_for_url,
)


@pytest.fixture(autouse=True)
def _reset_robots():
    h._Robots._cache.clear()
    yield
    h._Robots._cache.clear()


def pdf_bytes(text: str) -> bytes:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), text)
    return doc.tobytes()


def client(body: bytes, ctype: str = "application/pdf") -> HttpClient:
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=body, headers={"content-type": ctype})

    return HttpClient("nse", transport=httpx.MockTransport(handler), min_interval=0, max_retries=0)


REF = FilingRef(url="https://nsearchives.nseindia.in/annual_reports/AR_1.pdf", doc_type="annual_report", source="nse",
                period_end=date(2026, 3, 31), period_type="FY")


def test_pdf_is_stored_with_period_folder(tmp_path):
    st = Storage(tmp_path)
    res = fetch_filing(REF, "INE0DOCS0001", storage=st, http=client(pdf_bytes("hello")), exists=None)
    f = res.primary
    assert f is not None and f.ext == "pdf" and f.path.exists()
    assert f.path.parent == tmp_path / "raw" / "INE0DOCS0001" / "annual_report" / "FY26"
    assert f.path.name == f"{f.sha256}.pdf" and not res.duplicate


def test_known_sha_is_skipped(tmp_path):
    st = Storage(tmp_path)
    res = fetch_filing(REF, "INE0DOCS0001", storage=st, http=client(pdf_bytes("x")), exists=lambda sha: 42)
    assert res.duplicate and res.primary.duplicate_of == 42 and not res.primary.path.exists()


def test_zip_is_unpacked(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("part1.pdf", pdf_bytes("small"))
        z.writestr("AR/part2.pdf", pdf_bytes("bigger annual report text " * 50))
        z.writestr("data.xml", b"<?xml version='1.0'?><xbrl/>")
        z.writestr("__MACOSX/._part1.pdf", b"junk")
        z.writestr("readme.exe", b"MZ")
    res = fetch_filing(REF.model_copy(update={"url": "https://x.nseindia.com/a.zip"}), "INE0DOCS0001",
                       storage=Storage(tmp_path), http=client(buf.getvalue(), "application/zip"), exists=None)
    assert res.container.ext == "zip"
    assert sorted(f.name for f in res.files) == ["data.xml", "part1.pdf", "part2.pdf"]
    assert res.primary.name == "part2.pdf" and all(f.path.exists() for f in res.files)
    res.discard_raw(Storage(tmp_path))
    assert not any(f.path.exists() for f in res.files)


def test_disk_guard(tmp_path, monkeypatch):
    st = Storage(tmp_path)
    monkeypatch.setattr(st, "has_space", lambda: False)
    with pytest.raises(DiskFullError):
        fetch_filing(REF, "X", storage=st, http=client(b"%PDF-1.4"), exists=None)


def test_keep_raw_policy(monkeypatch):
    from stockintel.core import config

    for policy, deep, want in [("all", False, True), ("none", True, False), ("deep_tier", False, False), ("deep_tier", True, True)]:
        monkeypatch.setenv("STOCKINTEL_STORAGE__KEEP_RAW_PDF", policy)
        config.get_settings.cache_clear()
        assert keep_raw_policy(deep) is want


def test_helpers():
    assert detect_ext(b"%PDF-1.7 ...") == "pdf"
    assert detect_ext(b"PK\x03\x04rest") == "zip"
    assert detect_ext(b"<html><body>x") == "html"
    assert source_for_url("https://nsearchives.nseindia.in/x.pdf") == "nse"
    assert source_for_url("https://www.bseindia.com/xml-data/corpfiling/AttachLive/x.pdf") == "bse"


def test_incomplete_pdf_is_refused_and_not_stored(tmp_path):
    whole = pdf_bytes("hello")
    with pytest.raises(IncompleteFile):
        fetch_filing(REF, "INE0DOCS0001", storage=Storage(tmp_path), http=client(whole[: len(whole) // 3]), exists=None)
    assert not list(tmp_path.rglob("*.pdf"))


def test_readable_pdf_without_end_marker_is_complete():
    assert pdf_is_complete(pdf_bytes("hello").replace(b"%%EOF", b""))


def test_incomplete_annual_report_comes_from_the_other_exchange(monkeypatch):
    from stockintel.jobs import flows
    from stockintel.markets.india import exchange_service as ex

    other = REF.model_copy(update={"source": "bse", "url": "https://www.bseindia.com/a.pdf"})
    monkeypatch.setattr(ex, "alternate_annual_report", lambda ref, isin: other)

    def process(ref, isin):
        if ref.source == "nse":
            raise IncompleteFile("cut")
        return ref.url

    assert flows._process_or_alternate(REF, "INE0DOCS0001", process) == other.url
    with pytest.raises(IncompleteFile):
        flows._process_or_alternate(REF.model_copy(update={"doc_type": "transcript"}), "INE0DOCS0001", process)
