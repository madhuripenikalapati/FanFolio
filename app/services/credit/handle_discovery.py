"""
Discover a creator's other social handles from their YouTube channel.

Two kinds of evidence, treated very differently:

  * DECLARED — links the creator put on their own YouTube About page or in the
    channel description. These are theirs; if any exist for a platform, the
    choice is made only among them and nothing else is considered.
  * SEARCHED — accounts a web search returned. A search always returns something:
    fan pages, namesakes, parody accounts. So a searched account is used only
    when an LLM, shown the search result it came from, says it is clearly this
    creator's own. If none is, the platform is left empty. It never falls back to
    "the first result" — a wrong account silently corrupts the audience and
    income read, which is worse than a missing one.

`source` in the result says which kind each handle is, so later steps can be
more careful with searched ones.
"""

from __future__ import annotations

import asyncio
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
    "twitter": [r"(?<![A-Za-z0-9-])(?:twitter|x)\.com/([A-Za-z0-9_]+)"],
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


async def _llm_confirm(name: str, youtube_handle: str | None, platform: str,
                       found: list[dict], timeout: float = 15.0) -> str | None:
    """
    Of the accounts a web search returned, the one that is clearly the creator's
    OWN — or None. Shown the search result each came from, so it can tell an
    official account from a fan page or a namesake. No answer means no account:
    this never guesses.
    """
    key = (settings.openai_api_key or "").strip()
    if not found or not key:
        return None
    names = [f["handle"] for f in found]
    prompt = (
        f'Creator: "{name}"' + (f' (YouTube {youtube_handle})' if youtube_handle else '') + '. '
        f'A web search for their {platform} account returned these accounts, each with the '
        f'search result it appeared in:\n{json.dumps(found, ensure_ascii=False)}\n'
        f'Which ONE, if any, is clearly this creator\'s OWN official {platform} account? '
        f'Fan pages, parody or tribute accounts, namesakes, brands, agencies and unrelated '
        f'accounts are NOT theirs. If no result clearly shows the account is theirs, answer null. '
        f'Return STRICT JSON: {{"handle": "<one of the listed handles>" or null}}.'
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
            return None
        pick = json.loads(resp.json()["choices"][0]["message"]["content"]).get("handle")
        return pick if pick in names else None
    except Exception:
        return None


async def discover_handles(name: str, description: str | None = None,
                           youtube_handle: str | None = None) -> dict:
    """
    Best-effort discovery of a creator's other social handles.
      1. Declared links: the YouTube About page, then the channel description.
      2. Only for platforms with no declared link: a web search, confirmed by an
         LLM that sees the search results. Unconfirmed -> left empty.
    Returns {handles, source, candidates}; source is "youtube_links" |
    "description" | "search" | None per platform.
    """
    platforms = ("instagram", "tiktok", "twitter")
    handles: dict[str, str | None] = {p: None for p in platforms}
    source: dict[str, str | None] = {p: None for p in platforms}
    candidates: dict[str, list[str]] = {p: [] for p in platforms}

    # 1. What the creator declares themselves.
    page_blob = await _about_page_blob(youtube_handle) if youtube_handle else ""
    declared: dict[str, dict[str, str]] = {p: {} for p in platforms}       # handle -> where it was declared
    for p in platforms:
        for h in _all_candidates(page_blob, p):
            declared[p].setdefault(h, "youtube_links")
        for h in _all_candidates(description or "", p):
            declared[p].setdefault(h, "description")

    # 2. Web search, only where nothing is declared. All platforms at once.
    to_search = [p for p in platforms if not declared[p] and name]
    results = await asyncio.gather(*[serper_keys.search(f"{name} official {p}", num=5) for p in to_search])
    searched: dict[str, list[dict]] = {p: [] for p in platforms}
    for p, organic in zip(to_search, results):
        for r in (organic or []):
            blob = f"{r.get('link', '')} {r.get('title', '')} {r.get('snippet', '')}"
            for h in _all_candidates(blob, p):
                if all(f["handle"] != h for f in searched[p]):
                    searched[p].append({"handle": h, "result_title": (r.get("title") or "")[:120],
                                        "result_snippet": (r.get("snippet") or "")[:200],
                                        "result_link": (r.get("link") or "")[:120]})

    async def choose(p: str) -> tuple[str | None, str | None]:
        if declared[p]:
            own = list(declared[p])
            pick = own[0] if len(own) == 1 else await _llm_pick(name, p, own[:8])
            return pick, declared[p].get(pick)
        pick = await _llm_confirm(name, youtube_handle, p, searched[p][:8])
        return pick, ("search" if pick else None)

    picks = await asyncio.gather(*[choose(p) for p in platforms])
    for p, (h, src) in zip(platforms, picks):
        handles[p], source[p] = h, src
        candidates[p] = list(declared[p]) or [f["handle"] for f in searched[p]]

    return {"handles": handles, "source": source, "candidates": candidates}
