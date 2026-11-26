"""
Serper API key pool with credit-aware rotation.

Each Serper key has a limited credit balance; when one runs out ("Not enough
credits" / 400, or 403/429), this rotates to the next key and retries. All
controversy/web-search requests go through `search()`. Degrades to None (no
penalty) when every key is exhausted or on error — never raises, never hangs.
"""

from __future__ import annotations

import threading

import httpx

from app.core.config import settings

_SEARCH_URL = "https://google.serper.dev/search"


def _load_keys() -> list[str]:
    keys: list[str] = []
    for k in (settings.serper_api_keys or "").split(","):
        k = k.strip()
        if k and k not in keys:
            keys.append(k)
    single = (settings.serper_api_key or "").strip()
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


def _is_exhausted(resp: httpx.Response) -> bool:
    if resp.status_code in (402, 403, 429):
        return True
    if resp.status_code == 400:
        try:
            return "credit" in resp.json().get("message", "").lower()
        except Exception:
            return False
    return False


async def search(query: str, num: int = 10, timeout: float = 6.0) -> list[dict] | None:
    """Run a Serper search, rotating keys on exhaustion. Returns organic results
    (list) or None if no key worked / on error."""
    if not _KEYS:
        return None
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            for _ in range(len(_KEYS)):
                resp = await client.post(
                    _SEARCH_URL,
                    headers={"X-API-KEY": _current(), "Content-Type": "application/json"},
                    json={"q": query, "num": num},
                )
                if _is_exhausted(resp):
                    _advance()
                    continue
                if resp.status_code != 200:
                    return None
                return resp.json().get("organic", [])
    except Exception:
        return None
    return None   # all keys exhausted
