"""
Content niche for RPM — read from what the creator actually publishes.

Niche sets the base RPM (a 6x spread between "general" and "finance"), so it has to
be right. Keyword matching on the channel description got it wrong for most real
creators: nearly every description says "for business inquiries", so tech, podcast
and review channels all came out as "business".

Here the LLM reads the channel's own recent video titles + description and picks ONE
label from the fixed RPM table. It supplies an INPUT; the income arithmetic stays in
`income_model`. If the call is unavailable, the old keyword detector is the fallback.
"""

from __future__ import annotations

import json

import httpx

from app.core.config import settings
from app.services.credit.income_model import _NICHE_RPM_USD
from app.services.llm import _detect_niche

NICHES = tuple(_NICHE_RPM_USD)


def _fallback(channel: dict) -> dict:
    text = ((channel.get("keywords") or "") + " " + (channel.get("description") or "")).lower()
    return {"niche": _detect_niche(text), "source": "keyword_fallback"}


async def classify_niche(channel: dict, recent_videos: list[dict], timeout: float = 12.0) -> dict:
    key = (settings.openai_api_key or "").strip()
    titles = [v.get("title") for v in (recent_videos or []) if v.get("title")][:30]
    if not key or not titles:
        return _fallback(channel)

    system = (
        "Classify a YouTube channel's CONTENT niche for ad-RPM purposes, judging from what "
        "its videos are actually about (the titles), not from boilerplate in the description "
        "such as 'for business inquiries'. Pick exactly one label from: "
        f"{', '.join(NICHES)}. Podcasts and interview shows take the niche of their typical "
        "subject matter. Use 'general' only if no label fits. "
        'Return STRICT JSON: {"niche": str, "reason": str (one short sentence)}.'
    )
    payload = {"channel": channel.get("name"), "description": (channel.get("description") or "")[:600],
               "recent_video_titles": titles}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": settings.openai_model or "gpt-4o-mini",
                      "messages": [{"role": "system", "content": system},
                                   {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                      "response_format": {"type": "json_object"},
                      "temperature": 0, "max_tokens": 80},
            )
        if resp.status_code != 200:
            return _fallback(channel)
        d = json.loads(resp.json()["choices"][0]["message"]["content"])
    except Exception:
        return _fallback(channel)

    niche = str(d.get("niche") or "").strip().lower()
    if niche not in NICHES:
        return _fallback(channel)
    return {"niche": niche, "source": "llm_titles", "reason": d.get("reason")}
