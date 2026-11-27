"""
Deterministic, auditable personal-income model for creators.

WHY THIS EXISTS: an LLM must not freehand the final income numbers — they don't
reconcile (a stated "$1-3 RPM" came out implying $0.05). Here every line is pure
arithmetic on observed inputs, so `AdSense = monetised_views x RPM x fx` ALWAYS
reconciles and is auditable. The LLM/web only ever supply INPUTS (detected
sponsor frequency, niche); the arithmetic lives in code.

Each revenue line returns its value AND the assumptions behind it (views, rate,
count) so the number can be checked. Streams that can't be sized from public data
are listed as `unquantified`, never given a token value. Company turnover /
valuation / equity are never counted as personal income.

Everything here is an EXPERT PRIOR to be re-fit on real creator earnings; the
constants are named and grouped so they are easy to calibrate.
"""

from __future__ import annotations

import math
from typing import Any

INR_PER_USD = 83.0

# ── Long-form AdSense RPM (USD per 1000 monetised views), before geo/language ──
_NICHE_RPM_USD = {
    "finance": 9.0, "business": 6.0, "tech": 5.0, "education": 4.0, "health": 3.5,
    "beauty": 3.0, "food": 2.5, "travel": 2.5, "entertainment": 2.0, "gaming": 2.0,
    "general": 1.5,
}
# Country factor on RPM (advertiser value of the audience).
_GEO_FACTOR = {"US": 1.0, "GB": 0.85, "CA": 0.80, "AU": 0.80, "DE": 0.70,
               "AE": 0.6, "SG": 0.6, "IN": 0.40}
_GEO_DEFAULT = 0.35
# Regional-language Indian channels monetise well below India-English — extra factor.
_REGIONAL_LANG_FACTOR = 0.55
_REGIONAL_LANGS = ("telugu", "tamil", "hindi", "kannada", "malayalam", "bengali",
                   "marathi", "gujarati", "punjabi", "bhojpuri", "odia", "assamese")
_SHORTS_RPM_USD = 0.10          # Shorts monetise far lower than long-form
_RPM_RANGE = 0.40              # ±40% band on RPM -> low/high AdSense

# ── Sponsorship: price per integration is viewers-based, region-adjusted ──
#    INR charged per 1000 expected views of a sponsored long-form video.
_SPONSOR_INR_PER_K_VIEWS = {"IN_REGIONAL": 120.0, "IN": 200.0, "INTL": 450.0}
_INTEGRATIONS_PER_MONTH = {"frequent": 3.0, "occasional": 1.0, "rare": 0.4}

# ── Affiliate: share of AdSense, by niche (tech/finance/review lean heavily on it) ──
_AFFILIATE_SHARE = {"tech": 0.35, "finance": 0.40, "business": 0.25,
                    "education": 0.20, "beauty": 0.25, "health": 0.15}
_AFFILIATE_DEFAULT = 0.06

# ── Bottom-up operating costs (NOT a blanket %) ──
_VIDEOS_PER_EDITOR = 18.0       # one editor sustains ~18 videos/month
_SALARY_INR = 35_000.0          # avg monthly cost per team member
_BASE_TEAM = 1.0                # the creator + minimal support floor
_FIXED_OPEX_INR = 60_000.0      # studio, gear, software, admin
_TAX_RATE = 0.30


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _is_regional_language(name: str, keywords: str) -> bool:
    blob = f"{name} {keywords}".lower()
    return any(lang in blob for lang in _REGIONAL_LANGS)


def estimate_personal_income(data: dict, niche: str, brand_deals: dict | None) -> dict:
    """
    Deterministic monthly PERSONAL take-home income from public signals.

    `data` is the raw youtube collector output (channel + metrics + videos).
    Returns an auditable breakdown with low/base/high take-home scenarios.
    """
    channel = data.get("channel", {}) or {}
    metrics = data.get("metrics", {}) or {}
    country = (channel.get("country") or "").upper()
    name = channel.get("name") or ""
    keywords = (channel.get("keywords") or "") + " " + (channel.get("description") or "")
    regional = _is_regional_language(name, keywords)

    # ---- monthly monetised views, split long-form vs shorts (reconciling base) ----
    cadence = metrics.get("upload_cadence_days") or 7
    videos_per_month = _clamp(round(30.0 / cadence), 1, 90)
    lf_n = metrics.get("long_form_count", 0) or 0
    sh_n = metrics.get("shorts_count", 0) or 0
    observed = max(1, lf_n + sh_n)
    lf_per_month = videos_per_month * lf_n / observed
    sh_per_month = videos_per_month * sh_n / observed

    lf_views = metrics.get("last5_avg_views") or metrics.get("p50_views") or metrics.get("avg_views") or 0
    lf_lo = metrics.get("p10_views") or round(lf_views * 0.6)
    lf_hi = metrics.get("p90_views") or round(lf_views * 1.6)
    sh_views = round((metrics.get("avg_views") or 0) * 0.7)   # shorts proxy

    monthly_lf_views = lf_views * lf_per_month
    monthly_sh_views = sh_views * sh_per_month
    monthly_views_total = round(monthly_lf_views + monthly_sh_views)

    # ---- RPM (niche x geo x language), with an explicit band ----
    geo = _GEO_FACTOR.get(country, _GEO_DEFAULT)
    lang_factor = _REGIONAL_LANG_FACTOR if regional else 1.0
    rpm_base = round(_NICHE_RPM_USD.get(niche, _NICHE_RPM_USD["general"]) * geo * lang_factor, 2)
    rpm_lo, rpm_hi = round(rpm_base * (1 - _RPM_RANGE), 2), round(rpm_base * (1 + _RPM_RANGE), 2)

    def adsense(lf_v: float, rpm: float) -> float:
        return (lf_v * lf_per_month / 1000.0 * rpm
                + monthly_sh_views / 1000.0 * _SHORTS_RPM_USD) * INR_PER_USD

    ad_base = adsense(lf_views, rpm_base)
    ad_lo = adsense(lf_lo, rpm_lo)
    ad_hi = adsense(lf_hi, rpm_hi)

    # ---- sponsorship: integrations/month x price-per-integration (views-based) ----
    freq = (brand_deals or {}).get("deal_frequency")
    brands_found = (brand_deals or {}).get("available") and (brand_deals or {}).get("brands")
    integ_pm = _INTEGRATIONS_PER_MONTH.get(freq, 0.0)
    region_key = "IN_REGIONAL" if regional else ("IN" if country == "IN" else "INTL")
    price_per_k = _SPONSOR_INR_PER_K_VIEWS[region_key]
    price_per_integration = lf_views / 1000.0 * price_per_k
    sponsor_base = integ_pm * price_per_integration
    sponsor_lo = sponsor_base * 0.6
    sponsor_hi = sponsor_base * 1.8   # frequency/pricing is the most uncertain input

    # ---- affiliate: share of AdSense (quantified only for affiliate-heavy niches) ----
    aff_share = _AFFILIATE_SHARE.get(niche, _AFFILIATE_DEFAULT)
    aff_base, aff_lo, aff_hi = ad_base * aff_share, ad_lo * aff_share, ad_hi * aff_share

    gross_base = ad_base + sponsor_base + aff_base
    gross_lo = ad_lo + sponsor_lo + aff_lo
    gross_hi = ad_hi + sponsor_hi + aff_hi

    # ---- bottom-up operating cost (team scaled to output + fixed) ----
    team = _BASE_TEAM + math.ceil(videos_per_month / _VIDEOS_PER_EDITOR)
    opex = team * _SALARY_INR + _FIXED_OPEX_INR

    def take_home(gross: float) -> float:
        return max(0.0, (gross - opex) * (1 - _TAX_RATE))

    th_base, th_lo, th_hi = take_home(gross_base), take_home(gross_lo), take_home(gross_hi)

    unquantified = ["Undisclosed / private sponsorships", "Memberships & Super Thanks (no public data)"]
    if not brands_found:
        unquantified.insert(0, "Brand sponsorships (none detected in public data)")

    coverage = "reasonable" if (lf_n + sh_n) >= 8 and country else "partial"

    return {
        "available": True,
        "method": "deterministic_bottom_up",
        # consumed by the floor model (USD) — conservative/base
        "low_inr": round(th_lo), "mid_inr": round(th_base), "high_inr": round(th_hi),
        "scenarios": {"conservative_inr": round(th_lo), "base_inr": round(th_base), "strong_inr": round(th_hi)},
        "streams": {
            "adsense": {"base_inr": round(ad_base), "low_inr": round(ad_lo), "high_inr": round(ad_hi),
                        "monthly_longform_views": round(monthly_lf_views),
                        "monthly_shorts_views": round(monthly_sh_views),
                        "rpm_usd": rpm_base, "rpm_band_usd": [rpm_lo, rpm_hi],
                        "fx_inr_per_usd": INR_PER_USD, "regional_language": regional,
                        "basis": f"{round(monthly_views_total):,} monthly views × ${rpm_base} RPM × ₹{INR_PER_USD}"},
            "sponsorship": {"base_inr": round(sponsor_base), "low_inr": round(sponsor_lo), "high_inr": round(sponsor_hi),
                            "integrations_per_month": integ_pm, "price_per_integration_inr": round(price_per_integration),
                            "basis": f"{integ_pm}/mo × ₹{round(price_per_integration):,} ({region_key} rate on {round(lf_views):,} views)"
                            if integ_pm else "No paid integrations detected"},
            "affiliate": {"base_inr": round(aff_base), "low_inr": round(aff_lo), "high_inr": round(aff_hi),
                          "share_of_adsense": aff_share, "basis": f"{int(aff_share*100)}% of AdSense ({niche} niche)"},
        },
        "operating_cost": {"team_size_est": int(team), "monthly_opex_inr": round(opex),
                           "basis": f"{int(team)} people × ₹{int(_SALARY_INR):,} + ₹{int(_FIXED_OPEX_INR):,} fixed",
                           "tax_rate": _TAX_RATE},
        "gross_business_inr": round(gross_base),
        "unquantified_streams": unquantified,
        "excluded_from_personal_income": ["Company turnover", "Company valuation", "Equity / business bank balances"],
        "coverage": coverage,
        "personal_take_home": True, "includes_sponsorships": bool(integ_pm),
        "note": "Deterministic estimate from public signals; constants are an expert prior pending validation on real earnings.",
    }
