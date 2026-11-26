"""
Apify API token pool with quota-aware rotation.

Apify's free tier has a monthly compute limit per account; pool several tokens
(APIFY_API_KEYS comma-separated + APIFY_API_KEY) and rotate to the next on a
quota/limit error (402/429, or 403). All actor runs go through `current()` and
call `advance_on_error()` when a run fails on limits.
"""

from __future__ import annotations

import threading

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


def current() -> str:
    return _KEYS[_idx] if _KEYS else (settings.apify_api_key or "")


def advance() -> None:
    global _idx
    with _lock:
        if _KEYS:
            _idx = (_idx + 1) % len(_KEYS)


def is_quota_status(status_code: int) -> bool:
    return status_code in (402, 429, 403)
