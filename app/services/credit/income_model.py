"""
Deterministic, auditable personal-income model for creators.

WHY THIS EXISTS: an LLM must not freehand the final income numbers — they don't
reconcile (a stated "$1-3 RPM" came out implying $0.05). Here every line is pure
arithmetic on observed inputs, so `AdSense = monetised_views x RPM x fx` ALWAYS
reconciles and is auditable. The LLM/web only ever supply INPUTS (detected
sponsor frequency, niche); the arithmetic lives in code.

WHO OWNS WHICH RISK (so discounts are never stacked):
  * This model owns PERFORMANCE variation: the conservative / base / strong
    scenarios are a bad / typical / good month of VIEWS and deal flow, all priced
    at the same base rates.
  * Rate uncertainty (is the RPM really $X?) is NOT folded into the scenarios. It
    is reported separately as `rate_sensitivity_inr` for display; the floor model
    covers estimation uncertainty with its single "unverified income" discount.
  * Trajectory (growing/declining) is owned by the floor model, so scenarios use
    the median of recent videos, not the latest five.
  * EVIDENCE: the conservative month — the only scenario the floor lends against —
    is scaled by an evidence factor: each format's share of income, weighted by how
    many of its videos back the estimate (full weight at 8). One long-form video
    can't carry a sponsorship income the lender relies on. It is a proportional
    factor on take-home (not a cut to gross before fixed costs), so a data gap
    tightens the floor without being magnified into a knockout. Base/strong are
    left unweighted.

Each revenue line returns its value AND the inputs behind it (views, rate, count)
so the number can be checked. Streams that can't be sized from public data are
listed as `unquantified`, never given a token value. Company turnover / valuation
/ equity are never counted as personal income. The creator's own pay is NOT a
business cost — the take-home IS their pay.

Everything here is an EXPERT PRIOR to be re-fit on real creator earnings; the
constants are named and grouped so they are easy to calibrate.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any

INR_PER_USD = 83.0

# ── Format split ──
# YouTube Shorts can be up to 3 minutes (since Oct 2024). Anything <= 180s is
# priced as a Short; the collector's own `is_short` (<= 60s) undercounts them.
_SHORT_MAX_SECONDS = 180
_MATURE_DAYS = 7               # per-video view estimates are noisy before this
_FULL_EVIDENCE_VIDEOS = 8      # videos of a format needed for its income to count fully in the floor
_FULL_EVIDENCE_DEALS = 4       # sponsored Instagram posts seen for that income to count fully

# ── Back-catalogue views ──
# A month's channel views = this month's uploads in their first 30 days PLUS the
# tail of older videos. In steady state that equals uploads/month x views per video
# over its life. Using the collector's own decay curve (65% of views by day 30,
# 94% by day 180) and stopping at 180 days (conservative: ignores the long tail):
_CATALOG_VIEWS_MULTIPLIER = 0.94 / 0.65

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
_SHORTS_RPM_USD = 0.10         # US Shorts RPM; geo/language factors apply on top
_RPM_RANGE = 0.40              # ±40% rate uncertainty -> rate_sensitivity (display only)

# ── Sponsorship: price per integration is viewers-based, region-adjusted ──
#    INR charged per 1000 expected views of a sponsored long-form video.
_SPONSOR_INR_PER_K_VIEWS = {"IN_REGIONAL": 120.0, "IN": 200.0, "INTL": 450.0}
_INTEGRATIONS_PER_MONTH = {"frequent": 3.0, "occasional": 1.0, "none": 0.0}
_SPONSOR_BAD_MONTH = 0.6       # deal flow in a weak month
_SPONSOR_GOOD_MONTH = 1.8      # deal flow in a strong month

# ── Affiliate: share of AdSense, by niche (tech/finance/review lean heavily on it) ──
_AFFILIATE_SHARE = {"tech": 0.35, "finance": 0.40, "business": 0.25,
                    "education": 0.20, "beauty": 0.25, "health": 0.15}
_AFFILIATE_DEFAULT = 0.06

# ── Bottom-up operating costs (production + overhead; the creator is NOT a cost) ──
_EDITOR_SALARY_INR = 35_000.0
_LONGFORM_PER_EDITOR = 18.0     # one editor sustains ~18 long-form videos/month
_SHORTS_PER_EDITOR = 60.0       # ... or ~60 Shorts/month
_FIXED_OVERHEAD_BY_TIER_INR = {  # studio, gear, software, admin — scales with size
    "nano": 5_000.0, "micro": 15_000.0, "mid": 30_000.0, "large": 60_000.0, "mega": 150_000.0,
}
_MAX_COST_SHARE = 0.60          # costs can't exceed this share of a typical month's gross

# ── Personal income tax ──
# India, new regime (FY2025-26): slabs, s.87A rebate (nil tax up to ₹12L with
# marginal relief), surcharge, 4% cess. Applied to annualised net business income.
_IN_SLABS = ((400_000, 0.0), (800_000, 0.05), (1_200_000, 0.10), (1_600_000, 0.15),
             (2_000_000, 0.20), (2_400_000, 0.25), (math.inf, 0.30))
_IN_REBATE_LIMIT = 1_200_000
_IN_SURCHARGE = ((20_000_000, 0.25), (10_000_000, 0.15), (5_000_000, 0.10))  # income above -> rate
_IN_CESS = 0.04
_NON_IN_TAX_RATE = 0.30         # flat prior outside India


def _is_regional_language(name: str, keywords: str) -> bool:
    blob = f"{name} {keywords}".lower()
    return any(lang in blob for lang in _REGIONAL_LANGS)


def _duration_seconds(iso: str | None) -> int | None:
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso or "")
    if not m or not any(m.groups()):
        return None
    d, h, mi, s = (int(g or 0) for g in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def _age_days(published_at: str | None, now: datetime) -> float | None:
    if not published_at:
        return None
    try:
        dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, (now - dt).total_seconds() / 86400.0)


def _percentiles(values: list[float]) -> tuple[float, float, float]:
    """Bad / typical / good per-video views, viral outliers removed (IQR fence),
    using the same p15 / p50 / p85 convention as the YouTube collector."""
    v = sorted(x for x in values if x > 0)
    if not v:
        return 0.0, 0.0, 0.0
    n = len(v)
    q1, q3 = v[max(0, int(n * 0.25) - 1)], v[min(n - 1, int(n * 0.75))]
    kept = [x for x in v if x <= q3 + 1.5 * (q3 - q1)]
    if len(kept) >= 3:
        v, n = kept, len(kept)
    return (float(v[max(0, int(n * 0.15) - 1)]), float(v[max(0, int(n * 0.50) - 1)]),
            float(v[min(n - 1, int(n * 0.85))]))


def _format_stats(videos: list[dict], now: datetime) -> dict[str, Any]:
    """Uploads/month and bad/typical/good views per video, for long-form and Shorts.

    Upload rate = videos in the sample / days since the oldest one — exact for a
    most-recent-N sample, and not biased by whole-day rounding of upload gaps.
    """
    ages = [a for a in (_age_days(v.get("published_at"), now) for v in videos) if a is not None]
    window_days = max(7.0, max(ages)) if ages else 30.0

    longform, shorts = [], []
    for v in videos:
        secs = _duration_seconds(v.get("duration"))
        is_short = bool(v.get("is_short")) or (secs is not None and secs <= _SHORT_MAX_SECONDS)
        (shorts if is_short else longform).append(v)

    def views(group: list[dict], use_30d: bool) -> list[float]:
        mature = [v for v in group if (_age_days(v.get("published_at"), now) or 0) >= _MATURE_DAYS]
        pool = mature or group
        if use_30d:   # long-form: age-corrected 30-day views from the collector
            return [float(v.get("velocity_30d_est") or v.get("view_count") or 0) for v in pool]
        return [float(v.get("view_count") or 0) for v in pool]   # Shorts peak within days

    return {
        "window_days": round(window_days, 1),
        "longform_count": len(longform),
        "shorts_count": len(shorts),
        "longform_per_month": len(longform) / window_days * 30.0,
        "shorts_per_month": len(shorts) / window_days * 30.0,
        "longform_views": _percentiles(views(longform, True)),
        "shorts_views": _percentiles(views(shorts, False)),
    }


def _monthly_average(bad: float, typical: float, good: float, per_month: float) -> tuple[float, float, float]:
    """Per-video bad/good -> average video in a bad/good MONTH.

    A month's income is the sum of many videos, so a bad month is far less extreme
    than every video landing at the bad-video level at once. The spread narrows by
    sqrt(videos per month) — the same volume adjustment the consistency signal uses.
    With <= 1 video a month the per-video spread stands as is.
    """
    k = math.sqrt(max(1.0, per_month))
    return typical - (typical - bad) / k, typical, typical + (good - typical) / k


def _india_annual_tax(income: float) -> float:
    if income <= _IN_REBATE_LIMIT:
        return 0.0
    tax, lower = 0.0, 0.0
    for upper, rate in _IN_SLABS:
        if income > lower:
            tax += (min(income, upper) - lower) * rate
        lower = upper
    tax = min(tax, income - _IN_REBATE_LIMIT)          # marginal relief just above ₹12L
    surcharge = next((r for threshold, r in _IN_SURCHARGE if income > threshold), 0.0)
    return tax * (1 + surcharge) * (1 + _IN_CESS)


def _monthly_tax(net_monthly: float, india: bool) -> float:
    if net_monthly <= 0:
        return 0.0
    if india:
        return _india_annual_tax(net_monthly * 12.0) / 12.0
    return net_monthly * _NON_IN_TAX_RATE


def _tier(subscribers: int) -> str:
    if subscribers >= 10_000_000: return "mega"
    if subscribers >= 1_000_000: return "large"
    if subscribers >= 100_000: return "mid"
    if subscribers >= 10_000: return "micro"
    return "nano"


def estimate_personal_income(data: dict, niche: str | None, brand_deals: dict | None,
                             now: datetime | None = None, instagram: dict | None = None) -> dict:
    """
    Deterministic monthly PERSONAL take-home income from public signals.

    `data` is the raw youtube collector output (channel + metrics + recent_videos).
    `instagram` (optional) is the observed brand activity from `instagram_signals`
    (sponsored posts per month, views per sponsored post); when given, Instagram
    brand posts are priced as a further income stream.
    Returns an auditable breakdown with conservative/base/strong take-home scenarios.
    """
    now = now or datetime.now(timezone.utc)
    channel = data.get("channel", {}) or {}
    metrics = data.get("metrics", {}) or {}
    videos = data.get("recent_videos", []) or []
    country = (channel.get("country") or "").upper()
    india = country == "IN"
    name = channel.get("name") or ""
    keywords = (channel.get("keywords") or "") + " " + (channel.get("description") or "")
    regional = _is_regional_language(name, keywords)
    niche = niche if niche in _NICHE_RPM_USD else "general"
    tier = metrics.get("channel_tier") or _tier(int(channel.get("subscriber_count") or 0))

    # ---- views per video and uploads per month, by format ----
    fs = _format_stats(videos, now)
    lf_pm, sh_pm = fs["longform_per_month"], fs["shorts_per_month"]
    lf_bad, lf_typ, lf_good = _monthly_average(*fs["longform_views"], lf_pm)
    sh_bad, sh_typ, sh_good = _monthly_average(*fs["shorts_views"], sh_pm)

    # ---- RPM (niche x geo x language) ----
    geo = _GEO_FACTOR.get(country, _GEO_DEFAULT)
    lang_factor = _REGIONAL_LANG_FACTOR if regional else 1.0
    rpm = _NICHE_RPM_USD[niche] * geo * lang_factor
    shorts_rpm = _SHORTS_RPM_USD * geo * lang_factor

    # ---- sponsorship: integrations/month x price per integration (views-based) ----
    bd = brand_deals or {}
    detected = bool(bd.get("available"))
    freq = bd.get("deal_frequency") if detected else None
    # Prefer the STABLE per-video count (each video judged on its own). The single
    # frequency label leans on web snippets + transcripts (blocked on Render) and
    # flips run to run, swinging the limit — use it only as a fallback.
    counted_pm = bd.get("sponsored_per_month")
    if counted_pm is not None:
        sponsor_input, integ_raw = "per_video_count", float(counted_pm)
    else:
        sponsor_input, integ_raw = "frequency_label", _INTEGRATIONS_PER_MONTH.get(freq or "none", 0.0)
    # can't sell more long-form integrations than long-form videos published
    integ_pm = min(integ_raw, lf_pm) if lf_typ > 0 else 0.0
    region_key = "IN_REGIONAL" if regional else ("IN" if india else "INTL")
    price_per_k = _SPONSOR_INR_PER_K_VIEWS[region_key]
    price_per_integration = lf_typ / 1000.0 * price_per_k
    sponsor_typ = integ_pm * price_per_integration

    aff_share = _AFFILIATE_SHARE.get(niche, _AFFILIATE_DEFAULT)

    # ---- Instagram brand posts: sponsored posts/month x price per post ----
    #      Priced the same way as a YouTube integration: expected views x the regional
    #      rate per 1000 views. That sits at the low end of published Indian rate
    #      cards, which is the right side to err on for a lender.
    ig = instagram if (instagram or {}).get("available") else None
    ig_posts_pm = float(ig["sponsored_per_month"]) if ig else 0.0
    ig_views = float(ig["views_per_sponsored_post"]) if ig else 0.0
    ig_price = ig_views / 1000.0 * price_per_k
    ig_typ = ig_posts_pm * ig_price

    # How much of each format's income the floor may rely on, from the sample size behind it.
    lf_evidence = min(1.0, fs["longform_count"] / _FULL_EVIDENCE_VIDEOS)
    sh_evidence = min(1.0, fs["shorts_count"] / _FULL_EVIDENCE_VIDEOS)
    ig_evidence = min(1.0, ig["sponsored_seen"] / _FULL_EVIDENCE_DEALS) if ig else 0.0

    def month(lf_v: float, sh_v: float, sponsor_mult: float, opex: float,
              rate_scale: float = 1.0) -> dict[str, float]:
        lf_views = lf_v * lf_pm * _CATALOG_VIEWS_MULTIPLIER
        sh_views = sh_v * sh_pm
        ad_lf = lf_views / 1000.0 * rpm * rate_scale * INR_PER_USD
        ad_sh = sh_views / 1000.0 * shorts_rpm * rate_scale * INR_PER_USD
        ad = ad_lf + ad_sh
        sp = sponsor_typ * sponsor_mult * rate_scale     # integrations ride on long-form
        af = ad * aff_share
        ig_gross = ig_typ * sponsor_mult * rate_scale    # deal flow moves the same way on Instagram
        gross = ad + sp + af + ig_gross
        net = max(0.0, gross - opex)
        tax = _monthly_tax(net, india)
        return {"longform_views": lf_views, "shorts_views": sh_views, "adsense": ad,
                "sponsorship": sp, "affiliate": af, "instagram": ig_gross, "gross": gross, "opex": opex,
                "tax": tax, "take_home": net - tax,
                "longform_gross": ad_lf * (1 + aff_share) + sp, "shorts_gross": ad_sh * (1 + aff_share)}

    # ---- bottom-up operating cost: production scales with output; the creator is not a cost ----
    # Sized on a TYPICAL month and held fixed — costs don't fall in a bad month
    # (operating leverage is real downside). Capped at a share of typical gross.
    ig_all_posts_pm = float(ig["posts_per_month"]) if ig else 0.0
    production = (lf_pm / _LONGFORM_PER_EDITOR + (sh_pm + ig_all_posts_pm) / _SHORTS_PER_EDITOR) * _EDITOR_SALARY_INR
    overhead = _FIXED_OVERHEAD_BY_TIER_INR.get(tier, _FIXED_OVERHEAD_BY_TIER_INR["mid"])
    typical_gross = month(lf_typ, sh_typ, 1.0, 0.0)["gross"]
    opex = min(production + overhead, _MAX_COST_SHARE * typical_gross)
    cost_capped = production + overhead > opex

    bad = month(lf_bad, sh_bad, _SPONSOR_BAD_MONTH, opex)
    # Evidence factor: each format's share of the bad month's gross x its evidence weight.
    evidence_factor = ((bad["longform_gross"] * lf_evidence + bad["shorts_gross"] * sh_evidence
                        + bad["instagram"] * ig_evidence) / bad["gross"]) if bad["gross"] > 0 else 0.0
    conservative = bad["take_home"] * evidence_factor
    base = month(lf_typ, sh_typ, 1.0, opex)
    good = month(lf_good, sh_good, _SPONSOR_GOOD_MONTH, opex)
    rate_lo = month(lf_typ, sh_typ, 1.0, opex, rate_scale=1 - _RPM_RANGE)
    rate_hi = month(lf_typ, sh_typ, 1.0, opex, rate_scale=1 + _RPM_RANGE)

    def r(x: float) -> int:
        return int(round(x))

    unquantified = ["Undisclosed / private sponsorships", "Memberships & Super Thanks (no public data)"]
    if not detected:
        unquantified.insert(0, "Brand sponsorships (sponsor detection unavailable)")
    elif not integ_pm:
        unquantified.insert(0, "Brand sponsorships (none detected in public data)")
    if fs["shorts_count"] and integ_pm:
        unquantified.append("Brand integrations in Shorts")

    evidence_full = (lf_evidence == 1.0 or not fs["longform_count"]) and \
        (sh_evidence == 1.0 or not fs["shorts_count"])
    if ig and ig_evidence < 1.0 and ig_typ > 0:
        evidence_full = False
    coverage = "reasonable" if evidence_full and country else "partial"

    streams_extra: dict[str, Any] = {}
    if ig:
        streams_extra["instagram"] = {
            "base_inr": r(base["instagram"]), "low_inr": r(bad["instagram"]), "high_inr": r(good["instagram"]),
            "sponsored_posts_per_month": round(ig_posts_pm, 2), "sponsored_posts_seen": ig["sponsored_seen"],
            "posts_in_sample": ig.get("posts_in_window"), "sample_days": ig.get("window_days"),
            "views_per_sponsored_post": r(ig_views), "views_basis": ig.get("views_basis"),
            "price_per_post_inr": r(ig_price), "rate_inr_per_1000_views": price_per_k, "rate_region": region_key,
            "brands": ig.get("brands") or [],
            "basis": (f"{ig_posts_pm:.1f}/mo × ₹{r(ig_price):,} "
                      f"(₹{price_per_k:g} per 1000 views × {r(ig_views):,} views)")
            if ig_posts_pm else "No paid brand posts seen in recent Instagram posts",
        }

    return {
        "available": True,
        "method": "deterministic_bottom_up",
        # consumed by the floor model: bad / typical / good month of personal take-home
        "low_inr": r(conservative), "mid_inr": r(base["take_home"]), "high_inr": r(good["take_home"]),
        "scenarios": {"conservative_inr": r(conservative), "base_inr": r(base["take_home"]),
                      "strong_inr": r(good["take_home"])},
        "evidence": {"longform_weight": round(lf_evidence, 3), "shorts_weight": round(sh_evidence, 3),
                     "instagram_weight": round(ig_evidence, 3) if ig else None,
                     "full_weight_at_deals": _FULL_EVIDENCE_DEALS,
                     "full_weight_at_videos": _FULL_EVIDENCE_VIDEOS,
                     "evidence_factor": round(evidence_factor, 4),
                     "conservative_before_weighting_inr": r(bad["take_home"]),
                     "note": ("Conservative month (what the floor lends against) = bad-month take-home × "
                              "evidence factor (each format's income share × videos behind it / "
                              f"{_FULL_EVIDENCE_VIDEOS}). Base/strong are unweighted.")},
        "rate_sensitivity_inr": {"rates_minus_40pct": r(rate_lo["take_home"]),
                                 "rates_plus_40pct": r(rate_hi["take_home"]),
                                 "note": "Typical month at ±40% RPM and sponsor rates. Display only — not fed to the floor."},
        "inputs": {
            "window_days": fs["window_days"],
            "longform_videos_in_window": fs["longform_count"],
            "shorts_in_window": fs["shorts_count"],
            "longform_per_month": round(lf_pm, 2), "shorts_per_month": round(sh_pm, 2),
            "longform_30d_views_per_video": dict(zip(("p15", "p50", "p85"), map(r, fs["longform_views"]))),
            "shorts_views_per_video": dict(zip(("p15", "p50", "p85"), map(r, fs["shorts_views"]))),
            "longform_avg_video_by_month": {"bad": r(lf_bad), "typical": r(lf_typ), "good": r(lf_good)},
            "shorts_avg_video_by_month": {"bad": r(sh_bad), "typical": r(sh_typ), "good": r(sh_good)},
            "catalog_views_multiplier": round(_CATALOG_VIEWS_MULTIPLIER, 4),
            "short_max_seconds": _SHORT_MAX_SECONDS,
            "country": country or None, "niche": niche, "regional_language": regional, "tier": tier,
        },
        "streams": {
            "adsense": {"base_inr": r(base["adsense"]), "low_inr": r(bad["adsense"]), "high_inr": r(good["adsense"]),
                        "monthly_longform_views": r(base["longform_views"]),
                        "monthly_shorts_views": r(base["shorts_views"]),
                        "rpm_usd": round(rpm, 4), "shorts_rpm_usd": round(shorts_rpm, 4),
                        "fx_inr_per_usd": INR_PER_USD,
                        "basis": (f"({r(base['longform_views']):,} long-form views × ${rpm:.2f} + "
                                  f"{r(base['shorts_views']):,} Shorts views × ${shorts_rpm:.3f}) "
                                  f"/ 1000 × ₹{INR_PER_USD:g}")},
            "sponsorship": {"base_inr": r(base["sponsorship"]), "low_inr": r(bad["sponsorship"]),
                            "high_inr": r(good["sponsorship"]),
                            "input_method": sponsor_input, "deal_frequency": freq,
                            "sponsored_videos_seen": bd.get("sponsored_seen"),
                            "integrations_per_month": round(integ_pm, 2),
                            "price_per_integration_inr": r(price_per_integration),
                            "rate_inr_per_1000_views": price_per_k, "rate_region": region_key,
                            "basis": (f"{integ_pm:g}/mo × ₹{r(price_per_integration):,} "
                                      f"(₹{price_per_k:g} per 1000 views × {r(lf_typ):,} views)")
                            if integ_pm else "No paid integrations detected"},
            "affiliate": {"base_inr": r(base["affiliate"]), "low_inr": r(bad["affiliate"]),
                          "high_inr": r(good["affiliate"]), "share_of_adsense": aff_share,
                          "basis": f"{aff_share:.0%} of AdSense ({niche} niche)"},
            **streams_extra,
        },
        "platforms_priced": ["youtube", "instagram"] if ig else ["youtube"],
        "operating_cost": {"monthly_opex_inr": r(opex), "production_inr": r(production),
                           "overhead_inr": r(overhead), "capped_at_share_of_gross": cost_capped,
                           "basis": (f"({lf_pm:.1f} long-form/{_LONGFORM_PER_EDITOR:g} + {sh_pm + ig_all_posts_pm:.1f} Shorts and posts/"
                                     f"{_SHORTS_PER_EDITOR:g}) editors × ₹{_EDITOR_SALARY_INR:,.0f} + "
                                     f"₹{overhead:,.0f} {tier}-tier overhead"
                                     + (f", capped at {_MAX_COST_SHARE:.0%} of gross" if cost_capped else "")),
                           "creator_pay_is_a_cost": False},
        "tax": {"regime": "IN_new_regime_FY2025_26" if india else f"flat_{_NON_IN_TAX_RATE:.0%}",
                "monthly_inr": {"conservative": r(bad["tax"]), "base": r(base["tax"]), "strong": r(good["tax"])}},
        "gross_business_inr": r(base["gross"]),
        "unquantified_streams": unquantified,
        "excluded_from_personal_income": ["Company turnover", "Company valuation", "Equity / business bank balances"],
        "coverage": coverage,
        "personal_take_home": True, "includes_sponsorships": bool(integ_pm),
        "note": "Deterministic estimate from public signals; constants are an expert prior pending validation on real earnings.",
    }
