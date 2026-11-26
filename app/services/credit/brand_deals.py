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
