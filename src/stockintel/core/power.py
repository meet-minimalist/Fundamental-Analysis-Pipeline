"""Keep the computer awake while pipeline work runs.

On a laptop, Windows Modern Standby turns the network off after a few idle minutes, and
downloads stop until somebody wakes the PC. While a worker or the bootstrap runs, we ask
Windows not to sleep on idle (SetThreadExecutionState). This changes no system setting:
the request ends with the process, and closing the lid or the Start > Sleep button still work.

Turn it off with ``app.keep_awake: false`` in config/settings.yaml. On Linux / macOS it does nothing.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager

from stockintel.core.logging import get_logger

log = get_logger(__name__)

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _set_state(flags: int) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))  # type: ignore[attr-defined]
    except Exception as exc:  # pragma: no cover - only on unusual Windows setups
        log.warning("keep-awake request failed: %s", exc)
        return False


@contextmanager
def keep_awake(enabled: bool | None = None) -> Iterator[bool]:
    """Ask the OS not to sleep on idle inside this block. Yields True when the request is active."""
    if enabled is None:
        from stockintel.core.config import get_settings

        enabled = get_settings().app.keep_awake
    active = bool(enabled) and _set_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    if active:
        log.info("Keep-awake on: Windows will not sleep on idle while this process works")
    try:
        yield active
    finally:
        if active:
            _set_state(ES_CONTINUOUS)
