"""File storage under DATA_ROOT.

Layout::

    DATA_ROOT/
      raw/{company_key}/{doc_type}/{period}/{sha256}.{ext}    original downloads
      text/{company_key}/{doc_type}/{sha256}.json.gz          parsed pages (keeps page numbers)
      reports/{company_key}/{as_of}.md | .pdf | .facts.json   reports
      cache/                                                   HTTP cache
      backups/                                                 database dumps
      pgdata/                                                  embedded PostgreSQL (pilot)

``company_key`` is the ISIN, or a short tag (for example "_industry") for documents without a company.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from stockintel.core.config import get_settings


@dataclass(frozen=True)
class StoredFile:
    path: Path
    sha256: str
    size: int


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            h.update(block)
    return h.hexdigest()


class Storage:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else get_settings().data_root
        self.raw_dir = self.root / "raw"
        self.text_dir = self.root / "text"
        self.reports_dir = self.root / "reports"
        self.cache_dir = self.root / "cache"
        self.backups_dir = self.root / "backups"

    # ------------------------------------------------------------------ raw files

    def raw_path(self, company_key: str, doc_type: str, period: str | None, sha256: str, ext: str) -> Path:
        ext = ext.lstrip(".").lower() or "bin"
        return self.raw_dir / company_key / doc_type / (period or "undated") / f"{sha256}.{ext}"

    def save_raw(
        self, data: bytes, *, company_key: str, doc_type: str, period: str | None = None, ext: str = "pdf"
    ) -> StoredFile:
        digest = sha256_bytes(data)
        path = self.raw_path(company_key, doc_type, period, digest, ext)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".part")
            tmp.write_bytes(data)
            tmp.replace(path)
        return StoredFile(path=path, sha256=digest, size=len(data))

    def delete_raw(self, path: Path) -> None:
        Path(path).unlink(missing_ok=True)

    # ------------------------------------------------------------------ parsed text

    def text_path(self, company_key: str, doc_type: str, sha256: str) -> Path:
        return self.text_dir / company_key / doc_type / f"{sha256}.json.gz"

    def save_pages(
        self, pages: list[str], *, company_key: str, doc_type: str, sha256: str, meta: dict[str, Any] | None = None
    ) -> Path:
        """Save page texts (index 0 = page 1) as gzip JSON."""
        path = self.text_path(company_key, doc_type, sha256)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"pages": pages, "meta": meta or {}}, ensure_ascii=False).encode("utf-8")
        with gzip.open(path, "wb", compresslevel=6) as fh:
            fh.write(payload)
        return path

    @staticmethod
    def load_pages(path: Path | str) -> list[str]:
        with gzip.open(path, "rb") as fh:
            return json.loads(fh.read().decode("utf-8"))["pages"]

    # ------------------------------------------------------------------ reports

    def report_paths(self, company_key: str, as_of: date) -> dict[str, Path]:
        base = self.reports_dir / company_key / as_of.isoformat()
        base.parent.mkdir(parents=True, exist_ok=True)
        return {
            "md": base.with_suffix(".md"),
            "pdf": base.with_suffix(".pdf"),
            "facts": base.with_suffix(".facts.json"),
        }

    # ------------------------------------------------------------------ disk

    def free_gb(self) -> float:
        self.root.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(self.root).free / 1e9

    def has_space(self) -> bool:
        return self.free_gb() >= get_settings().storage.disk_guard_min_free_gb
