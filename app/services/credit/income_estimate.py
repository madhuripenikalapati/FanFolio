"""
Realistic income estimate (LLM + web), including sponsorships.

AdSense-only (views × RPM) badly underestimates established creators, whose real
money is brand deals / sponsorships. This estimates TOTAL monthly income the way
analytics platforms (HypeAuditor, Hafi) do — from reach, engagement, niche and
industry sponsorship rates — cross-checked against web earning estimates, and
summarized by the LLM into a conservative range.

HONEST: this is still an ESTIMATE, not verified earnings. It replaces the worse
AdSense-only estimate for the pre-screen; a real loan still needs income verified
via Account Aggregator / the creator connecting their accounts. The LLM estimates
an INPUT (income); the scoring formula stays deterministic.
"""

from __future__ import annotations

import json

import httpx

from app.core.config import settings
from app.services.credit import serper_keys

_SYSTEM = (
    "You estimate a creator's income for a LENDER, so what matters is realistic "
    "PERSONAL take-home monthly income in INR — the money they could actually use to "
    "repay a loan — NOT gross business revenue. Start from total earnings (AdSense + "
    "brand sponsorships + integrations, using reach, engagement, niche, country, "
    "industry rates and any web estimates), then subtract typical creator business "
    "costs (editors, production, studio, team, management, taxes) — often 40-60% for "
    "an established channel. Return a CONSERVATIVE personal-income range; the low_inr "
    "is the safe floor a lender should rely on. "
    'Return STRICT JSON: {"gross_business_inr": int, "low_inr": int, "mid_inr": int, '
    '"high_inr": int, "basis": str (one sentence), "confidence": "low"|"medium"|"high"}. '
    "low/mid/high are PERSONAL take-home; gross_business_inr is total revenue."
)


async def estimate_income(summary: dict, adsense_monthly_usd: float, timeout: float = 20.0) -> dict:
    key = (settings.openai_api_key or "").strip()
    name = summary.get("channel") or ""
    if not key or not name:
        return {"available": False}

    # Web estimates (HypeAuditor / Hafi / Social Blade etc.) as grounding.
    organic = await serper_keys.search(f"{name} estimated monthly income earnings sponsorship", num=6)
    web = [f"- {r.get('title','')}: {r.get('snippet','')}" for r in (organic or [])][:6]

    platforms = summary.get("platforms", {}) or {}
    context = {
        "creator": name,
        "country": summary.get("country"),
        "niche": summary.get("niche"),
        "youtube_subscribers": summary.get("subscribers"),
        "platform_audiences": platforms.get("audiences"),
        "youtube_engagement_pct": summary.get("engagement_rate_pct"),
        "adsense_only_estimate_usd_month": round(adsense_monthly_usd, 2),
        "web_earning_estimates": web,
    }
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": settings.openai_model or "gpt-4o-mini",
                      "messages": [{"role": "system", "content": _SYSTEM},
                                   {"role": "user", "content": json.dumps(context)}],
                      "response_format": {"type": "json_object"},
                      "temperature": 0.2, "max_tokens": 160},
            )
        if resp.status_code != 200:
            return {"available": False}
        d = json.loads(resp.json()["choices"][0]["message"]["content"])
    except Exception:
        return {"available": False}

    low, mid, high = int(d.get("low_inr", 0)), int(d.get("mid_inr", 0)), int(d.get("high_inr", 0))
    if mid <= 0:
        return {"available": False}
    low = low or round(mid * 0.6)
    high = high or round(mid * 1.6)
    return {
        "available": True,
        "low_inr": low, "mid_inr": mid, "high_inr": high,
        "gross_business_inr": int(d.get("gross_business_inr", 0)) or None,
        "basis": d.get("basis"), "confidence": d.get("confidence"),
        "includes_sponsorships": True, "personal_take_home": True,
        "web_grounded": bool(web),
    }
