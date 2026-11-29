"""
Apify API token pool with quota-aware rotation.

Apify's free tier has a monthly compute limit per account; pool several tokens
(APIFY_API_KEYS comma-separated + APIFY_API_KEY) and rotate to the next on a
quota/limit error (402/429, or 403). All actor runs go through `current()` and
call `advance_on_error()` when a run fails on limits.
"""

from __future__ import annotations

import threading
import time

from app.core.config import settings


def _load() -> list[str]:
    keys: list[str] = []
    for k in (settings.apify_api_keys or "").split(","):
        k = k.strip()
        if k and k not in keys:
            keys.append(k)
    single = (settings.apify_api_key or "").strip()
    if single and single not in keys:
        keys.insert(0, single)
    return keys


_KEYS = _load()
_idx = 0
_lock = threading.Lock()


def count() -> int:
    return len(_KEYS)


# token -> time it may be tried again. A token refused for quota stays out of use
# for a while instead of the pool just "moving to the next one": several runs go out
# at once (Instagram sends two), and when each refused run stepped the index, two
# steps on a two-token pool landed back on the empty token.
_resting: dict[str, float] = {}
_REST_OUT_OF_CREDIT = 3600.0     # monthly credit used up: no point retrying soon
_REST_RATE_LIMITED = 60.0        # too many requests: back shortly


def current() -> str:
    """The first token not resting; if all are resting, the one due back soonest."""
    if not _KEYS:
        return settings.apify_api_key or ""
    now = time.time()
    with _lock:
        for k in _KEYS:
            if _resting.get(k, 0.0) <= now:
                return k
        return min(_KEYS, key=lambda k: _resting.get(k, 0.0))


def rest(token: str, status_code: int = 403) -> None:
    """Take a refused token out of use for a while. Safe to call from concurrent runs."""
    seconds = _REST_RATE_LIMITED if status_code == 429 else _REST_OUT_OF_CREDIT
    with _lock:
        _resting[token] = time.time() + seconds


def available() -> int:
    now = time.time()
    with _lock:
        return sum(1 for k in _KEYS if _resting.get(k, 0.0) <= now)


def advance() -> None:
    """Kept for callers that rotate blindly: rests whichever token is current."""
    rest(current())


def is_quota_status(status_code: int) -> bool:
    return status_code in (402, 429, 403)
