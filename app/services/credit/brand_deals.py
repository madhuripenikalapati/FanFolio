"""
Brand-deal / sponsorship profile — the creator's commercial income, observed.

Follower-based income estimates are generic. What a lender really wants is the
creator's ACTUAL commercial activity: which brands sponsor them, how big those
brands are, and — most importantly for credit — whether sponsors are RECURRING.
Recurring sponsors = contracted, predictable, forward-visible income, which is
the most bankable thing a creator has (almost like a salary). No bank can see it.

Multi-source because no single source is complete:
  * video descriptions  — "sponsored by X", affiliate links, discount codes
  * web search          — known sponsors / brand-deal mentions (catches verbal
                          podcast reads that aren't in metadata)
The LLM then synthesizes: brands, tier, recurring vs one-off, est. value, and an
income-stability read.

HONEST: partial coverage (verbal-read sponsors only show via web), and it is an
ESTIMATE. Shown + fed to the analyst note; not yet heavily weighted in the score
(pending back-test). The LLM reads data; it does not set the deterministic score.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone

import httpx

from app.core.config import settings
from app.services.credit import serper_keys
from app.services.credit.transcripts import sample_many

_SIGNALS = ("sponsor", "sponsored", "brought to you", "use code", "discount code",
            "promo code", "partner", "affiliate", "paid partnership", "#ad", "collab")
_LINK_RE = re.compile(r"https?://[^\s)]+", re.I)


def _desc_sponsor_evidence(recent_videos: list[dict], limit: int = 25) -> list[str]:
    out: list[str] = []
    for v in (recent_videos or [])[:limit]:
        desc = (v.get("description") or "")
        lo = desc.lower()
        if any(s in lo for s in _SIGNALS):
            links = [l for l in _LINK_RE.findall(desc) if "youtube.com" not in l and "youtu.be" not in l]
            out.append(f"{v.get('title','')[:40]}: {desc[:160]} | links: {links[:3]}")
    return out[:8]


async def brand_deal_profile(channel_name: str, recent_videos: list[dict],
                             timeout: float = 22.0) -> dict:
    key = (settings.openai_api_key or "").strip()
    if not key or not channel_name:
        return {"available": False}

    desc_evidence = _desc_sponsor_evidence(recent_videos)
    # Transcripts of recent long-form videos catch VERBAL sponsor reads.
    long_vids = [v.get("video_id") for v in (recent_videos or [])
                 if v.get("video_id") and not v.get("is_short")][:3]
    organic_task = serper_keys.search(f"{channel_name} sponsors brand deals sponsorship", num=6)
    transcripts, organic = await asyncio.gather(sample_many(long_vids), organic_task)
    web = [f"{r.get('title','')}: {r.get('snippet','')}" for r in (organic or [])][:6]
    if not desc_evidence and not web and not transcripts:
        return {"available": False}

    system = (
        "You profile a creator's brand sponsorships for a LENDER. From the evidence "
        "(video TRANSCRIPT samples where sponsors are read aloud, video descriptions, "
        "and web mentions), identify real brand sponsors, judge "
        "whether sponsorships look RECURRING (same brands repeatedly = stable, "
        "contracted income) or one-off, and the brand tier. Do not invent brands not "
        "supported by the evidence. "
        'Return STRICT JSON: {"brands": [str], "recurring": bool, '
        '"deal_frequency": "none"|"occasional"|"frequent", '
        '"brand_tier": "unknown"|"small"|"mid"|"large", '
        '"income_stability": str (one sentence: how reliable this commercial income is), '
        '"note": str (one sentence summary)}.'
    )
    payload = {"creator": channel_name,
               "video_transcript_samples": transcripts or ["(no transcripts available)"],
               "description_evidence": desc_evidence or ["(no sponsor text in descriptions)"],
               "web_mentions": web or ["(none found)"]}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": settings.openai_model or "gpt-4o-mini",
                      "messages": [{"role": "system", "content": system},
                                   {"role": "user", "content": json.dumps(payload)}],
                      "response_format": {"type": "json_object"},
                      "temperature": 0.2, "max_tokens": 250},
            )
        if resp.status_code != 200:
            return {"available": False}
        d = json.loads(resp.json()["choices"][0]["message"]["content"])
    except Exception:
        return {"available": False}

    return {
        "available": True,
        "brands": d.get("brands", [])[:8],
        "recurring": bool(d.get("recurring")),
        "deal_frequency": d.get("deal_frequency"),
        "brand_tier": d.get("brand_tier"),
        "income_stability": d.get("income_stability"),
        "note": d.get("note"),
        "evidence_sources": {"descriptions": len(desc_evidence), "web": len(web),
                             "transcripts": len(transcripts)},
    }


# ── Deterministic sponsored-video COUNT (the pricing input) ──────────────────
# The single "frequent/occasional/none" label above is unstable: it leans on web
# snippets + transcripts (blocked on Render) and flips between runs, swinging the
# loan limit. For PRICING, count paid videos directly — each long-form video judged
# ON ITS OWN (title + description), exactly like the Instagram per-post reader. A
# video gets the same answer whatever else is in the sample, so the count is stable.

_VIDEO_READ_CONCURRENCY = 10
_VIDEO_READ_SAMPLE = 20         # most recent long-form videos judged
_MIN_VIDEO_READ_SHARE = 0.8     # below this share read, the count isn't trusted

_VIDEO_SYSTEM = (
    "You read ONE of a creator's YouTube videos for a LENDER and decide whether it carries a "
    "PAID BRAND SPONSORSHIP — a brand that paid the creator to promote it in this video.\n"
    "Count as paid: a dedicated sponsor read or integration (\"this video is sponsored by X\", "
    "\"thanks to X for sponsoring\"), a brand discount / promo code, a paid partnership, a clearly "
    "sponsored product segment with the brand's own link.\n"
    "Do NOT count: the creator's OWN product, merch, course, app, Patreon or membership; affiliate "
    "or \"gear I use\" links with no paid relationship stated; a brand merely mentioned or being the "
    "video's topic; generic links (the creator's social, Discord, website). When unsure, do not count.\n"
    "You are given one video's title and description. Judge it alone.\n"
    'Return STRICT JSON: {"paid": bool, "brand": str (the sponsor; empty unless paid)}.'
)


def _video_age_days(published_at: str | None, now: datetime) -> float | None:
    if not published_at:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(published_at, fmt).replace(tzinfo=timezone.utc)
            return max(0.0, (now - dt).total_seconds() / 86400.0)
        except ValueError:
            continue
    return None


async def _read_one_video(client: httpx.AsyncClient, key: str, creator: str,
                          video: dict) -> tuple[bool, str] | None:
    """(is_paid, brand) for one video, judged on its own. None if the read failed."""
    payload = {"creator": creator, "video": {
        "title": (video.get("title") or "")[:160],
        "description": (video.get("description") or "")[:800]}}
    try:
        resp = await client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"model": settings.openai_model or "gpt-4o-mini",
                  "messages": [{"role": "system", "content": _VIDEO_SYSTEM},
                               {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                  "response_format": {"type": "json_object"},
                  "temperature": 0, "seed": 7, "max_tokens": 40},
        )
        if resp.status_code != 200:
            return None
        d = json.loads(resp.json()["choices"][0]["message"]["content"])
        return bool(d.get("paid")), str(d.get("brand") or "").strip()
    except Exception:
        return None


async def sponsored_video_rate(creator_name: str, recent_videos: list[dict],
                               timeout: float = 20.0) -> dict:
    """Stable count of sponsored long-form videos per month — the pricing input.

    Each video is judged on its own (one call per video, run concurrently), so the
    answer for a video doesn't depend on its neighbours and the monthly rate is
    reproducible across runs. Returns available=False when it can't be trusted, and
    the caller falls back to the old frequency label.
    """
    key = (settings.openai_api_key or "").strip()
    # Sponsorships are long-form integrations; skip Shorts (priced separately / rarely paid reads).
    vids = [v for v in (recent_videos or [])
            if not v.get("is_short") and (v.get("title") or v.get("description"))][:_VIDEO_READ_SAMPLE]
    if not key or len(vids) < 3:
        return {"available": False}

    now = datetime.now(timezone.utc)
    ages = [a for a in (_video_age_days(v.get("published_at"), now) for v in vids) if a is not None]
    if not ages:
        return {"available": False}
    window_days = max(7.0, max(ages))

    gate = asyncio.Semaphore(_VIDEO_READ_CONCURRENCY)

    async def one(client: httpx.AsyncClient, v: dict):
        async with gate:
            return await _read_one_video(client, key, creator_name, v)

    async with httpx.AsyncClient(timeout=timeout) as client:
        results = await asyncio.gather(*[one(client, v) for v in vids])
    read = [r for r in results if r is not None]
    if len(read) < max(1, len(vids) * _MIN_VIDEO_READ_SHARE):
        return {"available": False}

    paid = [(i, r[1]) for i, r in enumerate(results) if r is not None and r[0]]
    seen = len(paid)
    brands = list(dict.fromkeys(b for _, b in paid if b))[:8]
    return {
        "available": True,
        "sponsored_per_month": round(seen / window_days * 30.0, 2),
        "sponsored_seen": seen,
        "videos_read": len(read),
        "window_days": round(window_days, 1),
        "brands": brands,
    }
