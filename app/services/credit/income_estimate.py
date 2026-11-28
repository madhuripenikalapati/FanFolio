"""
Realistic personal-income estimate (LLM + web), classification-aware.

AdSense-only (views × RPM) badly underestimates established creators, whose real
money is brand deals, multi-channel presence and, for creator-founders, company
compensation. But the opposite error is just as dangerous for a lender: inventing
income a creator may not personally take home, or counting company turnover /
equity as if it were spendable salary.

So this estimator does three things the old one did not:
  1. CLASSIFIES the creator (youtube_first / instagram_first / creator_founder /
     educator / media_business_owner) — income methodology differs by type.
  2. Separates QUANTIFIED streams (sized from public signals) from UNQUANTIFIED
     ones (clearly exist but can't be sized from outside — e.g. founder salary,
     dividends, private venture income). Unquantified streams are NOT given a
     token value; they are listed, and they widen the range / lower confidence.
  3. EXCLUDES company turnover, valuation and equity from personal income.

Output is personal-income SCENARIOS (conservative / moderate / strong), not a
single false-precision figure. It remains an ESTIMATE — a real loan still needs
income verified via Account Aggregator. The LLM estimates an INPUT; the scoring
formula stays deterministic.
"""

from __future__ import annotations

import json

import httpx

from app.core.config import settings
from app.services.credit import serper_keys

_SYSTEM = (
    "You estimate a creator's PERSONAL monthly take-home income in INR for a LENDER — "
    "the money that could actually repay a loan — never gross business revenue.\n\n"
    "Follow this method:\n"
    "1. CLASSIFY the creator as one of: youtube_first, instagram_first, creator_founder "
    "(also runs companies/ventures), educator (courses/cohorts/consulting), "
    "media_business_owner, media_personality (an actor, TV presenter/anchor, musician, athlete "
    "or other public figure whose main income is from work OUTSIDE their own channels — TV, "
    "films, shows, endorsements). Use the channel description, the platform audiences and the "
    "web context; a large following alone does not make someone youtube_first.\n"
    "2. List income streams you can QUANTIFY from public signals (reach, engagement, "
    "niche, country, industry rates, web estimates) with a monthly INR range and a one-line basis. "
    "Consider ALL typical streams, not just AdSense: brand sponsorships and integrations, "
    "AFFILIATE MARKETING (product / gadget / app links — often a MAJOR stream for tech, review, "
    "finance and education creators, easy to overlook), channel memberships / Super Thanks, "
    "paid courses or cohorts, and merchandise.\n"
    "   RPM ANCHOR — size AdSense with an RPM realistic for the audience's LANGUAGE and country, "
    "not a US rate: English/US ~$3-8 per 1000 views; India-English ~$1-3; regional-language Indian "
    "channels (Telugu, Tamil, Hindi, Kannada, etc.) ~$0.3-1.5. A regional-language channel earns far "
    "less per view than its raw view count suggests — never apply US RPM to it.\n"
    "3. List streams that clearly EXIST but you CANNOT size from public data "
    "(e.g. founder salary, dividends, private-venture income, undisclosed sponsorships) in "
    "unquantified_streams. NEVER invent a number for these — listing them is the correct answer.\n"
    "4. EXCLUDE company turnover, company valuation, equity and business bank balances from "
    "personal income — put them in `excluded`. Company money is not personal repayment capacity.\n"
    "5. Give PERSONAL take-home SCENARIOS (conservative / moderate / strong, INR/month) that are "
    "NET of realistic costs and taxes. Deduct 35-50% for a lean solo creator, but 55-70% for a "
    "high-OUTPUT operation with a team/studio (many uploads per month = editors, staff, studio). "
    "Take-home is well below gross. The conservative scenario must be genuinely conservative — a "
    "lender relies on it. If much is unquantified, WIDEN the range and set coverage='partial' and "
    "confidence='low' — do not pretend to precision you don't have.\n\n"
    'Return STRICT JSON: {"creator_type": str, "classification_reason": str, '
    '"quantified_streams": [{"name": str, "low_inr": int, "high_inr": int, "basis": str}], '
    '"unquantified_streams": [str], "excluded": [str], '
    '"conservative_inr": int, "moderate_inr": int, "strong_inr": int, '
    '"coverage": "partial"|"reasonable"|"high", "basis": str, '
    '"confidence": "low"|"medium"|"high"}. All *_inr are PERSONAL take-home, not business revenue.'
)


async def estimate_income(summary: dict, adsense_monthly_usd: float, timeout: float = 25.0) -> dict:
    key = (settings.openai_api_key or "").strip()
    name = summary.get("channel") or ""
    if not key or not name:
        return {"available": False}

    # Web grounding — surfaces ventures/companies the creator runs, plus earning estimates.
    organic = await serper_keys.search(
        f"{name} creator income earnings sponsorships company founder ventures", num=6)
    web = [f"- {r.get('title','')}: {r.get('snippet','')}" for r in (organic or [])][:6]

    platforms = summary.get("platforms", {}) or {}
    context = {
        "creator": name,
        "channel_description": (summary.get("description") or "")[:500],
        "country": summary.get("country"),
        "niche": summary.get("niche"),
        "youtube_subscribers": summary.get("subscribers"),
        "platform_audiences": platforms.get("audiences"),
        "youtube_engagement_pct": summary.get("engagement_rate_pct"),
        "adsense_only_estimate_usd_month": round(adsense_monthly_usd, 2),
        "web_context": web,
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
                      "temperature": 0.2, "max_tokens": 600},
            )
        if resp.status_code != 200:
            return {"available": False}
        d = json.loads(resp.json()["choices"][0]["message"]["content"])
    except Exception:
        return {"available": False}

    conservative = int(d.get("conservative_inr", 0) or 0)
    moderate = int(d.get("moderate_inr", 0) or 0)
    strong = int(d.get("strong_inr", 0) or 0)
    if moderate <= 0:
        return {"available": False}
    conservative = conservative or round(moderate * 0.6)
    strong = strong or round(moderate * 1.6)
    unquantified = [s for s in (d.get("unquantified_streams") or []) if s][:8]
    coverage = d.get("coverage") if d.get("coverage") in ("partial", "reasonable", "high") else "partial"

    return {
        "available": True,
        # Floor model consumes low/mid/high (personal take-home) — kept for compatibility.
        "low_inr": conservative, "mid_inr": moderate, "high_inr": strong,
        "scenarios": {"conservative_inr": conservative, "moderate_inr": moderate, "strong_inr": strong},
        "creator_type": d.get("creator_type"),
        "classification_reason": d.get("classification_reason"),
        "quantified_streams": d.get("quantified_streams") or [],
        "unquantified_streams": unquantified,
        "excluded_from_personal_income": d.get("excluded") or [],
        "coverage": coverage,
        "basis": d.get("basis"),
        "confidence": d.get("confidence"),
        "includes_sponsorships": True, "personal_take_home": True,
        "web_grounded": bool(web),
    }
