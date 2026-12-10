"""Safe access to report files under ``DATA_ROOT/reports``."""

from __future__ import annotations

from pathlib import Path

from stockintel.core.storage import Storage


class OutsideReportsError(ValueError):
    """The stored path points outside ``DATA_ROOT/reports``."""


def reports_root() -> Path:
    return Storage().reports_dir.resolve()


def resolve_report_file(raw: str | None) -> Path | None:
    """Return the real path of a report file, or ``None`` when it does not exist.

    A relative path is read against ``DATA_ROOT`` (``reports/...``) or ``DATA_ROOT/reports``.
    Raises ``OutsideReportsError`` when the path (after symlinks and ``..``) leaves
    ``DATA_ROOT/reports``.
    """
    if not raw:
        return None
    root = reports_root()
    path = Path(raw)
    candidates = [path] if path.is_absolute() else [Storage().root / path, root / path]
    outside = False
    for cand in candidates:
        try:
            real = cand.resolve()
        except (OSError, RuntimeError):
            continue
        if not real.is_relative_to(root):
            outside = True
            continue
        if real.is_file():
            return real
    if outside and not any(_inside(c, root) for c in candidates):
        raise OutsideReportsError(raw)
    return None


def _inside(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root)
    except (OSError, RuntimeError):
        return False


def report_file_exists(raw: str | None) -> bool:
    try:
        return resolve_report_file(raw) is not None
    except OutsideReportsError:
        return False
