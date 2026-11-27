"""Windows-safe atomic file replacement, unlink, and exclusive creation helpers."""

from __future__ import annotations

import os
import time
from pathlib import Path


TRANSIENT_WINDOWS_WINERRORS = frozenset({5, 32, 33})
REPLACE_RETRY_DELAYS = (0.02, 0.04, 0.08, 0.12, 0.16, 0.2, 0.25, 0.3, 0.4, 0.5)
UNLINK_RETRY_DELAYS = (0.01, 0.02, 0.04, 0.08, 0.12)
LINK_RETRY_DELAYS = (0.01, 0.02, 0.04, 0.08, 0.12)


def is_transient_windows_error(exc: OSError) -> bool:
    return os.name == "nt" and (
        isinstance(exc, PermissionError)
        or getattr(exc, "winerror", None) in TRANSIENT_WINDOWS_WINERRORS
    )


def atomic_replace(
    src: str | Path,
    dst: str | Path,
    *,
    delays: tuple[float, ...] = REPLACE_RETRY_DELAYS,
) -> None:
    """Replace dst with src, retrying transient Windows sharing/access locks."""
    for delay in (*delays, None):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if delay is None or not is_transient_windows_error(exc):
                raise
            time.sleep(delay)


def safe_unlink(
    path: str | Path,
    *,
    ignore_errors: bool = True,
    delays: tuple[float, ...] = UNLINK_RETRY_DELAYS,
) -> None:
    """Remove path if present, retrying transient Windows sharing/access locks."""
    for delay in (*delays, None):
        try:
            os.unlink(path)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            if delay is None or not is_transient_windows_error(exc):
                if ignore_errors:
                    return
                raise
            time.sleep(delay)


def _create_exclusive_file(
    dst: str | Path,
    payload: bytes,
    *,
    delays: tuple[float, ...] = LINK_RETRY_DELAYS,
) -> bool:
    for delay in (*delays, None):
        try:
            descriptor = os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        except OSError as exc:
            if Path(dst).exists():
                return False
            if delay is None or not is_transient_windows_error(exc):
                raise
            time.sleep(delay)
            continue
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            return True
        except Exception:
            safe_unlink(dst, ignore_errors=True)
            raise
    return False


def publish_exclusive_file(
    src: str | Path,
    dst: str | Path,
    *,
    fallback_bytes: bytes | None = None,
    delays: tuple[float, ...] = LINK_RETRY_DELAYS,
) -> bool:
    """Atomically publish src to dst only if dst does not exist."""
    last_error: OSError | None = None
    for delay in (*delays, None):
        try:
            os.link(src, dst)
            return True
        except FileExistsError:
            return False
        except OSError as exc:
            if Path(dst).exists():
                return False
            winerror = getattr(exc, "winerror", None)
            if winerror == 1:
                last_error = exc
                break
            if not is_transient_windows_error(exc):
                raise
            last_error = exc
            if delay is not None:
                time.sleep(delay)
    if fallback_bytes is not None and last_error is not None and not Path(dst).exists():
        if getattr(last_error, "winerror", None) == 1 or is_transient_windows_error(last_error):
            return _create_exclusive_file(dst, fallback_bytes, delays=delays)
    if last_error is not None:
        raise last_error
    return False
