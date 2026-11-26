"""
YouTube API key pool with quota-aware rotation.

The YouTube Data API gives each key ~10,000 units/day, and analyzing one creator
spends a chunk of that — so a single key caps how many creators you can score per
day. This pools every key from settings (YOUTUBE_API_KEYS comma-separated, plus
the single YOUTUBE_API_KEY) and, when a key returns a quota error, rotates to the
next one and retries transparently. All collector requests go through `get()`.
"""

from __future__ import annotations

import threading

import httpx

from app.core.config import settings

_QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded"}


def _load_keys() -> list[str]:
    keys: list[str] = []
    for k in (settings.youtube_api_keys or "").split(","):
        k = k.strip()
        if k and k not in keys:
            keys.append(k)
    single = (settings.youtube_api_key or "").strip()
    if single and single not in keys:
        keys.insert(0, single)
    return keys


_KEYS = _load_keys()
_idx = 0
_lock = threading.Lock()


def count() -> int:
    return len(_KEYS)


def _current() -> str:
    return _KEYS[_idx] if _KEYS else ""


def _advance() -> None:
    global _idx
    with _lock:
        if _KEYS:
            _idx = (_idx + 1) % len(_KEYS)


def _is_quota_error(resp: httpx.Response) -> bool:
    if resp.status_code == 429:
        return True
    if resp.status_code == 403:
        try:
            reason = resp.json().get("error", {}).get("errors", [{}])[0].get("reason", "")
        except Exception:
            reason = ""
        return reason in _QUOTA_REASONS
    return False


async def get(client: httpx.AsyncClient, url: str, params: dict) -> httpx.Response:
    """
    GET with the current pool key injected. On a quota error, rotate to the next
    key and retry — up to one full pass over the pool. Returns the last response
    either way (caller still calls raise_for_status()).
    """
    if not _KEYS:
        return await client.get(url, params=params)   # no pool configured
    resp = await client.get(url, params={**params, "key": _current()})
    attempts = 1
    while _is_quota_error(resp) and attempts < len(_KEYS):
        _advance()
        resp = await client.get(url, params={**params, "key": _current()})
        attempts += 1
    return resp
