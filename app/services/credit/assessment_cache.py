"""
Short-lived store of finished creator assessments.

A full pre-screen takes a minute or more, almost all of it waiting on other
services (the Instagram read alone is 35-75s). The underlying data barely moves
within a day, so a finished assessment is kept and served again instantly until
it expires or the caller asks for a fresh run.

Two rules keep it honest:
  * Only COMPLETE assessments are kept. If a source could not be read this time
    (say Instagram timed out), the result is returned but not stored, so the next
    request tries again instead of repeating a degraded answer for hours.
  * Identical requests that arrive while one is still running share that run
    (a double click does not start two minute-long assessments).

In memory only: it empties when the server restarts, which is fine for its job.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

TTL_SECONDS = 12 * 3600
MAX_ENTRIES = 200

_store: dict[str, tuple[float, dict]] = {}
_running: dict[str, asyncio.Task] = {}


def make_key(*parts: Any) -> str:
    """Stable key from request parts; handles are case- and @-insensitive."""
    norm = []
    for p in parts:
        if isinstance(p, str):
            p = p.strip().lower().lstrip("@").rstrip("/")
        norm.append("" if p is None else str(p))
    return "|".join(norm)


def _fresh(key: str, now: float, ttl: float) -> tuple[float, dict] | None:
    hit = _store.get(key)
    if hit and now - hit[0] < ttl:
        return hit
    _store.pop(key, None)
    return None


async def get_or_compute(
    key: str,
    compute: Callable[[], Awaitable[dict]],
    *,
    refresh: bool = False,
    is_complete: Callable[[dict], bool] = lambda _r: True,
    clock: Callable[[], float] = time.time,
    ttl: float = TTL_SECONDS,
) -> tuple[dict, float, bool]:
    """Returns (result, assessed_at_epoch, served_from_store). Errors propagate and are never stored."""
    if not refresh:
        hit = _fresh(key, clock(), ttl)
        if hit:
            return hit[1], hit[0], True

    task = _running.get(key)
    if task is None:
        task = asyncio.ensure_future(compute())
        _running[key] = task
        task.add_done_callback(lambda _t, k=key: _running.pop(k, None))
    result = await asyncio.shield(task)

    at = clock()
    if is_complete(result):
        if len(_store) >= MAX_ENTRIES:
            _store.pop(min(_store, key=lambda k: _store[k][0]), None)   # drop the oldest
        _store[key] = (at, result)
    return result, at, False


def clear() -> None:
    _store.clear()
