"""
Instagram brand activity — how often a creator posts paid brand promotions, and
how many people see them.

For many creators (and most Indian ones) brand deals on Instagram are the main
income, and the YouTube-only estimate cannot see them. This reads the creator's
recent posts and reports two observations the income model can price:

  * sponsored posts per month   (count in the sample / days the sample covers)
  * views per sponsored post    (play counts of their reels)

Which posts are paid promotions is a reading task, not a word match: an outfit
credit ("Jewellery @brand") is not a paid post, while a reel co-posted with a
shop or a product is. Instagram's own paid-partnership label counts when present,
but most Indian brand posts don't carry it, so an LLM reads each caption and
answers one narrow question. It supplies an INPUT (a count); pricing and all
arithmetic live in `income_model`.

Honest limits: a public sample of ~20 posts; undisclosed deals are invisible;
stories are not captured. If the posts can't be read it returns available=False
and nothing is priced.
"""

from __future__ import annotations

import json
import statistics
from datetime import datetime, timezone
from typing import Any

import httpx

from app.core.config import settings

_MIN_POSTS = 3
_LIKES_TO_VIEWS = 10.0     # conservative reach proxy when a post has no play count

_SYSTEM = (
    "You read a creator's recent Instagram posts for a LENDER and decide which ones are PAID "
    "BRAND PROMOTIONS — posts the creator was most likely paid to publish.\n"
    "Count as paid: a post or reel that promotes a business — its product, service, shop, "
    "showroom, mall, jeweller, salon, restaurant, app, or a launch/inauguration; discount codes; "
    "posts labelled as a paid partnership. A REEL whose co-author is a business account (judge "
    "from the account name and caption: a shop, jeweller, salon, restaurant, clothing store, "
    "mall, brand) and whose caption is about that business counts, even if the caption is short.\n"
    "Do NOT count: a personal photo that merely CREDITS who supplied the outfit, styling, "
    "jewellery, make-up or photography in a list of tags (barter or courtesy); posts about the "
    "creator's own TV shows, films, videos or events; festival greetings; family and friends; "
    "posts co-authored with other people (friends, creators, photographers, event organisers). "
    "When unsure, do not count.\n"
    "Classify EVERY post, one entry per index, as exactly one of: "
    '"paid" (a paid brand promotion as defined above), "credit" (a personal post with courtesy '
    'credits), "own_work" (their own shows, films, videos, events), "personal" (everything else).\n'
    'Return STRICT JSON: {"posts": [{"index": int, "kind": "paid"|"credit"|"own_work"|"personal", '
    '"brand": str (the business promoted; empty unless kind is "paid")}]}.'
)


def _when(p: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(str(p.get("timestamp")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def _plays(p: dict) -> float:
    return float(p.get("videoPlayCount") or p.get("videoViewCount") or 0)


def observe(posts: list[dict], paid: dict[int, str], now: datetime | None = None) -> dict[str, Any]:
    """Turn a post sample + the indices judged paid into rates the income model can price."""
    now = now or datetime.now(timezone.utc)
    ages = [(now - t).total_seconds() / 86400.0 for t in (_when(p) for p in posts) if t]
    if len(posts) < _MIN_POSTS or not ages:
        return {"available": False, "reason": "too few dated posts"}
    window_days = max(7.0, max(ages))

    paid_plays = [v for v in (_plays(posts[i]) for i in paid if 0 <= i < len(posts)) if v > 0]
    all_plays = [v for v in (_plays(p) for p in posts) if v > 0]
    if len(paid_plays) >= 3:
        views, basis = statistics.median(paid_plays), "median plays of their sponsored reels"
    elif all_plays:
        views, basis = statistics.median(all_plays), "median plays of their recent reels"
    else:
        likes = [float(p.get("likesCount") or 0) for p in posts]
        views, basis = statistics.median(likes) * _LIKES_TO_VIEWS, f"median likes × {_LIKES_TO_VIEWS:g} (no play counts)"

    return {
        "available": True,
        "window_days": round(window_days, 1),
        "posts_in_window": len(posts),
        "posts_per_month": round(len(posts) / window_days * 30.0, 2),
        "sponsored_seen": len(paid),
        "sponsored_per_month": round(len(paid) / window_days * 30.0, 2),
        "views_per_sponsored_post": round(views),
        "views_basis": basis,
        "brands": list(dict.fromkeys(b for b in paid.values() if b))[:8],
    }


async def _read_posts(creator: str, posts: list[dict], timeout: float) -> dict[int, str] | None:
    """Indices of posts judged to be paid promotions -> brand. None if the reading is unavailable."""
    key = (settings.openai_api_key or "").strip()
    if not key:
        return None
    payload = {"creator": creator, "posts": [
        {"index": i, "type": p.get("productType") or p.get("type"),
         "labelled_paid_partnership": bool(p.get("paidPartnership")),
         "co_authors": [u.get("username") for u in (p.get("coauthorProducers") or [])][:3],
         "tagged": [u.get("username") for u in (p.get("taggedUsers") or [])][:4],
         "caption": (p.get("caption") or "")[:320]}
        for i, p in enumerate(posts)]}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": settings.openai_model or "gpt-4o-mini",
                      "messages": [{"role": "system", "content": _SYSTEM},
                                   {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                      "response_format": {"type": "json_object"},
                      "temperature": 0, "seed": 7, "max_tokens": 1500},
            )
        if resp.status_code != 200:
            return None
        items = json.loads(resp.json()["choices"][0]["message"]["content"]).get("posts") or []
    except Exception:
        return None
    out: dict[int, str] = {}
    for it in items:
        try:
            i = int(it.get("index"))
        except (TypeError, ValueError, AttributeError):
            continue
        if 0 <= i < len(posts) and str(it.get("kind") or "").lower() == "paid":
            out[i] = str(it.get("brand") or "").strip()
    return out


async def instagram_brand_activity(ig_data: dict | None, creator_name: str,
                                   now: datetime | None = None, timeout: float = 15.0) -> dict[str, Any]:
    """Observed paid-post rate and reach from an Instagram scrape. Never raises."""
    # pinned posts can be years old and would stretch the window
    posts = [p for p in ((ig_data or {}).get("recent_media") or []) if _when(p) and not p.get("isPinned")]
    posts.sort(key=lambda p: _when(p), reverse=True)     # stable order: the scraper's order varies run to run
    if len(posts) < _MIN_POSTS:
        return {"available": False, "reason": "posts not available"}
    paid = await _read_posts(creator_name, posts, timeout)
    if paid is None:
        return {"available": False, "reason": "posts could not be read"}
    for i, p in enumerate(posts):                       # Instagram's own label always counts
        if p.get("paidPartnership") and i not in paid:
            paid[i] = ""
    return observe(posts, paid, now)
