"""
Discover a creator's other social handles from their YouTube channel.

Creators almost always list their Instagram/TikTok/X in the channel description
or links. We parse those out so the application can pre-fill the handles (the
user can still edit/confirm them).
"""

from __future__ import annotations

import json
import re
import urllib.parse

import httpx

from app.core.config import settings
from app.services.credit import serper_keys

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# Strict URL patterns — safe on scraped HTML / search results (no false positives).
_URL_PATTERNS = {
    "instagram": [r"instagram\.com/([A-Za-z0-9_.]+)"],
    "tiktok": [r"tiktok\.com/@([A-Za-z0-9_.]+)"],
    "twitter": [r"(?:twitter|x)\.com/([A-Za-z0-9_]+)"],
}
# Loose patterns — ONLY for free-text descriptions like "Instagram: @handle".
# Too greedy for HTML (an 'x' inside any word would match), so url-only elsewhere.
_TEXT_PATTERNS = {
    "instagram": [r"insta(?:gram)?\s*[:\-]\s*@?([A-Za-z0-9_.]{3,30})"],
    "tiktok": [r"tiktok\s*[:\-]\s*@?([A-Za-z0-9_.]{3,30})"],
    "twitter": [r"(?:twitter)\s*[:\-]\s*@?([A-Za-z0-9_]{3,30})"],
}

# Paths that are not usernames.
_STOP = {
    "p", "reel", "reels", "explore", "tv", "stories", "channel", "watch",
    "share", "video", "status", "home", "hashtag", "intent", "i", "about",
}


def _clean(handle: str) -> str | None:
    h = handle.strip().strip("/@.").lower()
    if not h or h in _STOP or len(h) < 2:
        return None
    return h


def extract_social_handles(text: str | None, include_text_patterns: bool = False) -> dict[str, str | None]:
    """
    Return {instagram, tiktok, twitter} handles found in the text (or None).
    URL patterns always apply; loose "Platform: @handle" text patterns only when
    include_text_patterns=True (use for plain descriptions, NOT scraped HTML).
    """
    found: dict[str, str | None] = {"instagram": None, "tiktok": None, "twitter": None}
    if not text:
        return found
    for platform in found:
        pats = list(_URL_PATTERNS[platform])
        if include_text_patterns:
            pats += _TEXT_PATTERNS[platform]
        for pat in pats:
            for m in re.finditer(pat, text, flags=re.IGNORECASE):
                h = _clean(m.group(1))
                if h:
                    found[platform] = h
                    break
            if found[platform]:
                break
    return found


async def _about_page_blob(handle_or_id: str, timeout: float = 15.0) -> str:
    """Return the creator's About-page declared links as a decoded text blob."""
    h = (handle_or_id or "").strip()
    if not h:
        return ""
    if h.startswith("UC") and len(h) == 24:
        url = f"https://www.youtube.com/channel/{h}/about"
    else:
        url = f"https://www.youtube.com/@{h.lstrip('@')}/about"
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"})
        if resp.status_code != 200:
            return ""
    except Exception:
        return ""
    # YouTube wraps external links as redirect URLs: ...q=https%3A%2F%2F<decoded>
    urls = [urllib.parse.unquote(m) for m in re.findall(r"q=(https%3A%2F%2F[^\"&\\]+)", resp.text)]
    return " ".join(urls)


async def scrape_youtube_links(handle_or_id: str, timeout: float = 15.0) -> dict[str, str | None]:
    """Creator's declared links from the About page (first match per platform)."""
    return extract_social_handles(await _about_page_blob(handle_or_id, timeout))


def _all_candidates(text: str, platform: str) -> list[str]:
    """Every distinct handle candidate for a platform in the text (URL patterns)."""
    out: list[str] = []
    for pat in _URL_PATTERNS[platform]:
        for m in re.finditer(pat, text, flags=re.IGNORECASE):
            h = _clean(m.group(1))
            if h and h not in out:
                out.append(h)
    return out


async def _llm_pick(name: str, platform: str, candidates: list[str], timeout: float = 15.0) -> str | None:
    """
    Ask the LLM which candidate is the creator's OWN primary account (vs a side
    project / fund / unrelated account). Grounded: it only chooses from the real
    candidates we found — it cannot invent a handle.
    """
    key = (settings.openai_api_key or "").strip()
    if not candidates:
        return None
    if len(candidates) == 1 or not key:
        return candidates[0]
    prompt = (
        f'Creator name: "{name}". Candidate {platform} usernames found online: '
        f'{candidates}. Which ONE is the creator\'s own PRIMARY personal/official '
        f'{platform} account (not a side project, fund, brand, fan, or unrelated '
        f'account)? Choose only from the list. '
        f'Return STRICT JSON: {{"handle": "<one of the candidates, or null>"}}.'
    )
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": settings.openai_model or "gpt-4o-mini",
                      "messages": [{"role": "user", "content": prompt}],
                      "response_format": {"type": "json_object"},
                      "temperature": 0.0, "max_tokens": 40},
            )
        if resp.status_code != 200:
            return candidates[0]
        pick = json.loads(resp.json()["choices"][0]["message"]["content"]).get("handle")
        return pick if pick in candidates else candidates[0]
    except Exception:
        return candidates[0]


async def discover_handles(name: str, description: str | None = None,
                           youtube_handle: str | None = None) -> dict:
    """
    Best-effort discovery of a creator's other social handles, most reliable first:
      1. Scrape the YouTube About page (the creator's own declared links).
      2. Parse the description text.
      3. Web-search for anything still missing.
    The user confirms/edits in the UI — this only pre-fills.
    """
    handles: dict[str, str | None] = {"instagram": None, "tiktok": None, "twitter": None}
    source: dict[str, str | None] = {p: None for p in handles}

    # 1. Gather ALL candidates per platform: declared About-page links (best) +
    #    description text + web search.
    candidates: dict[str, list[str]] = {"instagram": [], "tiktok": [], "twitter": []}
    cand_source: dict[str, str] = {}

    page_blob = await _about_page_blob(youtube_handle) if youtube_handle else ""
    for platform in candidates:
        for h in _all_candidates(page_blob, platform):
            candidates[platform].append(h); cand_source.setdefault(platform, "youtube_links")
        for h in _all_candidates(description or "", platform):
            if h not in candidates[platform]:
                candidates[platform].append(h); cand_source.setdefault(platform, "description")

    for platform in candidates:
        if not name:
            continue
        organic = await serper_keys.search(f"{name} official {platform}", num=5)
        for r in (organic or []):
            blob = f"{r.get('link', '')} {r.get('title', '')} {r.get('snippet', '')}"
            for h in _all_candidates(blob, platform):
                if h not in candidates[platform]:
                    candidates[platform].append(h); cand_source.setdefault(platform, "search")

    # 2. LLM picks the creator's PRIMARY account from the real candidates.
    for platform in candidates:
        picked = await _llm_pick(name, platform, candidates[platform][:8])
        if picked:
            handles[platform], source[platform] = picked, cand_source.get(platform)

    return {"handles": handles, "source": source, "candidates": candidates}
