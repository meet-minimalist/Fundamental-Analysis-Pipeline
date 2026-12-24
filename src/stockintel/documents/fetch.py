"""Download a filing (``FilingRef``) into the raw store.

* Uses ``HttpClient(ref.source)`` (rate limit, retries, robots.txt).
* Checks free disk space first (``Storage.has_space``).
* SHA-256 dedupe: when a ``document`` row with the same hash exists, the result says
  ``duplicate`` and gives that document id (the file is not stored again).
* ZIP attachments are unpacked: PDF / XML / HTML / text members are stored as their own files.
* ``settings.storage.keep_raw_pdf`` (all | deep_tier | none) decides if the raw file stays after
  parsing; ``FetchResult.keep_raw`` carries the decision and ``discard_raw`` removes the files.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from stockintel.core.config import get_settings
from stockintel.core.contracts import FilingRef
from stockintel.core.http import HttpClient
from stockintel.core.logging import get_logger
from stockintel.core.periods import period_label
from stockintel.core.storage import Storage, sha256_bytes

log = get_logger(__name__)

# ZIP safety limits
MAX_ZIP_MEMBERS = 200
MAX_ZIP_TOTAL_BYTES = 1_500_000_000
MAX_ZIP_DEPTH = 2

KEEP_MEMBER_EXT = {"pdf", "xml", "xbrl", "html", "htm", "txt", "xhtml"}

ExistsFn = Callable[[str], int | None]  # sha256 -> document id or None


class DiskFullError(RuntimeError):
    """Free space under DATA_ROOT is below ``storage.disk_guard_min_free_gb``."""


class IncompleteFile(ValueError):
    """The server gave a PDF that ends in the middle (NSE keeps some half-uploaded annual reports)."""


@dataclass
class FetchedFile:
    path: Path
    sha256: str
    size: int
    ext: str
    name: str  # original file name (from the URL or the ZIP member)
    duplicate_of: int | None = None  # document id that already has this hash


@dataclass
class FetchResult:
    url: str
    container: FetchedFile  # the downloaded bytes (a PDF, or a ZIP)
    files: list[FetchedFile] = field(default_factory=list)  # parseable files (the container or ZIP members)
    content_type: str | None = None
    keep_raw: bool = True

    @property
    def primary(self) -> FetchedFile | None:
        """The main file to parse: the largest PDF, else the first file."""
        pdfs = [f for f in self.files if f.ext == "pdf"]
        if pdfs:
            return max(pdfs, key=lambda f: f.size)
        return self.files[0] if self.files else None

    @property
    def duplicate(self) -> bool:
        """True when every file is already known as a document."""
        return bool(self.files) and all(f.duplicate_of is not None for f in self.files)

    def discard_raw(self, storage: Storage | None = None) -> None:
        """Delete the raw files (used when the storage policy keeps text only)."""
        storage = storage or Storage()
        for f in {id(x): x for x in [self.container, *self.files]}.values():
            storage.delete_raw(f.path)


# --------------------------------------------------------------------------- helpers


def detect_ext(data: bytes, url: str = "", content_type: str | None = None) -> str:
    head = data[:1024].lstrip()
    if data[:4] == b"PK\x03\x04":
        return "zip"
    if head.startswith(b"%PDF") or b"%PDF-" in data[:1024]:
        return "pdf"
    low = head.lower()
    if low.startswith(b"<?xml") or b"<xbrl" in low:
        return "xml"
    if b"<html" in low or low.startswith(b"<!doctype html"):
        return "html"
    ct = (content_type or "").lower()
    for key, ext in (("pdf", "pdf"), ("zip", "zip"), ("xml", "xml"), ("html", "html"), ("text/plain", "txt")):
        if key in ct:
            return ext
    suffix = PurePosixPath(urlsplit(url).path).suffix.lower().lstrip(".")
    return suffix or "bin"


def pdf_is_complete(data: bytes) -> bool:
    """False for a PDF without an end marker that also has no readable page.

    A missing ``%%EOF`` alone is not an error: some valid files have other bytes at the end.
    """
    if b"%%EOF" in data[-65536:]:
        return True
    import pymupdf

    try:
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            return doc.page_count > 0
    except Exception:  # pymupdf raises several error types for broken files
        return False


def file_name_from_url(url: str) -> str:
    return unquote(PurePosixPath(urlsplit(url).path).name) or "download"


def period_key(ref: FilingRef) -> str | None:
    """Folder name for the period: FY25, FY25Q3, ... (None = 'undated')."""
    if ref.period_end is None:
        return None
    return period_label(ref.period_end, ref.period_type or "FY")


def source_for_url(url: str) -> str:
    """Guess the sources.yaml key from a URL host (nse, bse, ...)."""
    host = urlsplit(url).netloc.lower()
    for key, marker in (("nse", "nseindia"), ("bse", "bseindia"), ("sebi", "sebi.gov.in")):
        if marker in host:
            return key
    from stockintel.core.config import load_yaml

    for key, cfg in (load_yaml("sources").get("sources") or {}).items():
        base = (cfg or {}).get("base_url") or ""
        if base and urlsplit(base).netloc.lower().removeprefix("www.") in host:
            return key
    raise ValueError(f"No source in config/sources.yaml matches {host}; pass the source name")


def keep_raw_policy(company_is_deep_tier: bool | None) -> bool:
    """Apply ``settings.storage.keep_raw_pdf``: all | deep_tier | none."""
    policy = (get_settings().storage.keep_raw_pdf or "all").lower()
    if policy == "all":
        return True
    if policy == "none":
        return False
    return bool(company_is_deep_tier) if company_is_deep_tier is not None else True


def db_sha_lookup(sha256: str) -> int | None:
    """Default dedupe check: id of a ``document`` row with this hash (None when unknown)."""
    from sqlalchemy import select

    from stockintel.core import models as m
    from stockintel.core.db import session_scope

    with session_scope() as s:
        return s.execute(select(m.Document.id).where(m.Document.sha256 == sha256)).scalar_one_or_none()


def _safe_exists(exists: ExistsFn | None, sha: str) -> int | None:
    if exists is None:
        return None
    try:
        return exists(sha)
    except Exception as exc:  # noqa: BLE001 - dedupe is an optimisation; the store is idempotent
        log.warning("Dedupe lookup failed (%s); continuing without it", exc)
        return None


def unpack_zip(data: bytes, depth: int = 1) -> list[tuple[str, bytes]]:
    """Return (member name, bytes) of useful members; nested ZIPs are opened (max depth 2)."""
    out: list[tuple[str, bytes]] = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"bad ZIP file: {exc}") from exc
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_ZIP_MEMBERS:
            raise ValueError(f"ZIP has too many members ({len(infos)})")
        if sum(i.file_size for i in infos) > MAX_ZIP_TOTAL_BYTES:
            raise ValueError("ZIP is too large when unpacked")
        for info in sorted(infos, key=lambda i: i.filename):
            name = PurePosixPath(info.filename.replace("\\", "/")).name
            if not name or name.startswith(("._", "__MACOSX")) or "__MACOSX" in info.filename:
                continue
            blob = zf.read(info)
            ext = detect_ext(blob, name)
            if ext == "zip" and depth < MAX_ZIP_DEPTH:
                out.extend(unpack_zip(blob, depth + 1))
            elif ext in KEEP_MEMBER_EXT:
                out.append((name, blob))
    return out


# --------------------------------------------------------------------------- main entry


def fetch_filing(
    ref: FilingRef,
    company_key: str,
    *,
    storage: Storage | None = None,
    http: HttpClient | None = None,
    exists: ExistsFn | None = db_sha_lookup,
    deep_tier: bool | None = None,
) -> FetchResult:
    """Download ``ref.url`` and store it under ``raw/{company_key}/{doc_type}/{period}/``.

    ``exists`` maps a SHA-256 to a known document id (default: database lookup; pass ``None``
    to switch dedupe off). ``deep_tier`` feeds the keep-raw policy.
    """
    storage = storage or Storage()
    if not storage.has_space():
        raise DiskFullError(
            f"Free space {storage.free_gb():.1f} GB is below the disk guard "
            f"({get_settings().storage.disk_guard_min_free_gb} GB); download stopped"
        )
    own_client = http is None
    client = http or HttpClient(ref.source)
    try:
        resp = client.get(ref.url)
    finally:
        if own_client:
            client.close()
    data = resp.content
    content_type = resp.headers.get("content-type")
    if not data:
        raise ValueError(f"Empty download: {ref.url}")
    ext = detect_ext(data, ref.url, content_type)
    if ext == "pdf" and not pdf_is_complete(data):
        raise IncompleteFile(f"PDF is incomplete on the server ({len(data)} bytes): {ref.url}")
    period = period_key(ref)
    name = file_name_from_url(ref.url)
    sha = sha256_bytes(data)

    def store(blob: bytes, blob_ext: str, blob_name: str, blob_sha: str | None = None) -> FetchedFile:
        blob_sha = blob_sha or sha256_bytes(blob)
        dup = _safe_exists(exists, blob_sha)
        path = storage.raw_path(company_key, ref.doc_type, period, blob_sha, blob_ext)
        if dup is None:  # known documents are skipped (not stored again)
            path = storage.save_raw(
                blob, company_key=company_key, doc_type=ref.doc_type, period=period, ext=blob_ext
            ).path
        return FetchedFile(path=path, sha256=blob_sha, size=len(blob), ext=blob_ext, name=blob_name, duplicate_of=dup)

    container = store(data, ext, name, sha)
    files: list[FetchedFile]
    if ext == "zip":
        members = unpack_zip(data)
        files = [store(blob, detect_ext(blob, mname), mname) for mname, blob in members]
        if not files:
            log.warning("ZIP %s has no PDF/XML/HTML members", ref.url)
    else:
        files = [container]
    try:
        final_url = str(resp.request.url)
    except RuntimeError:
        final_url = ref.url
    result = FetchResult(
        url=final_url,
        container=container,
        files=files,
        content_type=content_type,
        keep_raw=keep_raw_policy(deep_tier),
    )
    log.info(
        "Fetched %s (%s, %d bytes, %d file(s)%s)",
        ref.url,
        ext,
        len(data),
        len(files),
        ", duplicate" if result.duplicate else "",
    )
    return result
