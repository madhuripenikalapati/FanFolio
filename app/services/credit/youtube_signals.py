"""
Real YouTube data -> credit features.

Pulls a creator's live public YouTube stats (via the existing collector) and maps
them into CreditFeatures the floor model consumes. What is REAL here:
  * growth trajectory  (velocity_trend_pct — real)
  * audience engagement (likes+comments/views — real)
  * income steadiness   (spread of real per-video views)
  * subscribers, tenure, upload cadence (real)

What is an ESTIMATE (clearly flagged): monthly income is views × an RPM proxy,
not verified earnings. Verified income comes later from Account Aggregator. This
is a PRE-SCREEN from public data — KYC, bank and bureau are still pending.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any

import asyncio
import math

from app.services.collectors import youtube
from app.services.credit import assessment_cache
from app.services.credit.controversy import check_controversy
from app.services.credit.sentiment import audience_sentiment
from app.services.credit.brand_deals import brand_deal_profile, sponsored_video_rate
from app.services.credit.features import CreditFeatures
from app.services.credit.income_model import INR_PER_USD, estimate_personal_income
from app.services.credit.niche import classify_niche
from app.services.llm import compute_revenue_proxy


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def _tenure_months(published_at: str | None) -> int | None:
    if not published_at:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(published_at, fmt).replace(tzinfo=timezone.utc)
            return max(0, int((datetime.now(timezone.utc) - dt).days / 30.44))
        except ValueError:
            continue
    return None


def _active_audience_score(active_ratio: float, engagement_rate_pct: float) -> float:
    """
    Audience HEALTH, not raw likes. Back-testing showed raw engagement rate is
    confounded with channel size (points the wrong way). The validated signal is
    the ACTIVE AUDIENCE ratio = avg views / subscribers (what fraction of the
    claimed audience actually shows up). ~20%+ watching is excellent. A small
    interaction component is kept as a secondary signal.
    """
    active = _clamp(active_ratio / 0.20 * 100.0)          # 20% of subs watching -> 100
    interaction = _clamp(engagement_rate_pct / 8.0 * 100.0)
    return round(0.8 * active + 0.2 * interaction)


def _growth_score(velocity_trend_pct: float) -> float:
    return _clamp((velocity_trend_pct + 50.0) / 100.0 * 100.0)   # -50%->0, +50%->100


def _consistency_from_views(p10: float, p50: float, p90: float, videos_per_month: float = 4.0) -> float:
    """
    MONTHLY income consistency, not per-video. Individual videos vary a lot, but
    monthly income is the sum of many videos — so posting volume stabilizes it
    (central-limit effect: effective spread shrinks by ~sqrt(videos/month)). A
    creator posting 40x/month has far steadier monthly income than one posting
    once, for the same per-video variance.
    """
    if p50 <= 0:
        return 50.0
    per_video_spread = (p90 - p10) / p50
    monthly_spread = per_video_spread / math.sqrt(max(1.0, videos_per_month))
    return _clamp(100.0 - monthly_spread * 25.0)


# The YouTube step is shared for a few minutes. The page asks for a quick
# YouTube-only look and the full multi-platform assessment at the same time; both
# need this step, and it should run once, not twice.
_SHARE_SECONDS = 600


async def collect_channel(handle: str) -> dict:
    """youtube.collect, run once per channel while requests for it overlap."""
    data, _at, _hit = await assessment_cache.get_or_compute(
        assessment_cache.make_key("yt-collect", handle), lambda: youtube.collect(handle),
        is_complete=lambda d: not d.get("error"), ttl=_SHARE_SECONDS)
    return data


async def features_from_youtube(handle: str, data: dict | None = None) -> dict[str, Any]:
    """
    Fetch live YouTube data for `handle` and build credit features + a summary.
    Returns {"error": ...} if the channel can't be resolved. Pass `data` when the
    caller has already collected the channel (so other work can start in parallel).

    The result is shared between overlapping requests for the same channel; each
    caller gets its own copy, because the multi-platform flow goes on to change it.
    """
    result, _at, _hit = await assessment_cache.get_or_compute(
        assessment_cache.make_key("yt-stage", handle), lambda: _build_from_youtube(handle, data),
        is_complete=lambda r: "error" not in r, ttl=_SHARE_SECONDS)
    return copy.deepcopy(result)


async def _build_from_youtube(handle: str, data: dict | None = None) -> dict[str, Any]:
    if data is None:
        data = await collect_channel(handle)
    if data.get("error"):
        return {"error": data["error"]}

    channel = data.get("channel", {})
    metrics = data.get("metrics", {})
    revenue = compute_revenue_proxy(data, None)          # legacy AdSense proxy (investor view)

    # Controversy (web) + sentiment (comments) + brand-deal profile + sponsored-video
    # count + content niche, in parallel.
    channel_name = channel.get("name") or handle
    recent = data.get("recent_videos", [])
    controversy, sentiment, brands, sponsor_rate, niche = await asyncio.gather(
        check_controversy(channel_name),
        audience_sentiment(recent),
        brand_deal_profile(channel_name, recent),
        sponsored_video_rate(channel_name, recent),
        classify_niche(channel, recent),
    )

    # The per-video count is the STABLE pricing input; the profile's frequency label
    # stays only for display. Merge the count into `brands` so income_model prefers it.
    if isinstance(brands, dict) and isinstance(sponsor_rate, dict) and sponsor_rate.get("available"):
        brands["sponsored_per_month"] = sponsor_rate["sponsored_per_month"]
        brands["sponsored_seen"] = sponsor_rate["sponsored_seen"]
        brands["sponsored_videos_read"] = sponsor_rate["videos_read"]
        if sponsor_rate.get("brands") and not brands.get("brands"):
            brands["brands"] = sponsor_rate["brands"]

    # Personal take-home income: deterministic bottom-up arithmetic. The LLM calls
    # above only supply inputs (niche, sponsor frequency); every rupee reconciles.
    income = estimate_personal_income(data, niche["niche"], brands)

    p10 = metrics.get("p10_views", 0) or 0
    p50 = metrics.get("p50_views", 0) or 0
    p90 = metrics.get("p90_views", 0) or 0
    engagement_pct = metrics.get("engagement_rate_pct", 0) or 0

    # Growth trend is unreliable for high-frequency posters: a creator posting
    # ~daily has only a ~2-week window in the 50-video sample, and brand-new
    # videos haven't matured, faking a decline. Dampen the trend toward 0 as
    # cadence gets faster (keep >=30% so real moves still register).
    raw_velocity = metrics.get("velocity_trend_pct", 0) or 0
    cadence = metrics.get("upload_cadence_days") or 7
    trend_damp = min(1.0, max(0.3, cadence / 4.0))
    velocity = round(raw_velocity * trend_damp, 1)
    _videos_per_month = max(1.0, min(60.0, 30.0 / cadence))   # cap at 60/mo

    features = CreditFeatures(
        creator_name=channel.get("name"),
        niche=niche["niche"],
        # personal take-home in a bad / typical / good month (estimate — NOT verified)
        monthly_income_usd_p10=round(income["low_inr"] / INR_PER_USD, 2),
        monthly_income_usd_p50=round(income["mid_inr"] / INR_PER_USD, 2),
        monthly_income_usd_p90=round(income["high_inr"] / INR_PER_USD, 2),
        # REAL performance signals
        growth_trend_pct=velocity,
        growth_score=_growth_score(velocity),
        # Audience health = active-audience ratio (views/subs), the back-tested signal
        engagement_score=_active_audience_score(
            ((metrics.get("avg_views") or 0) / channel["subscriber_count"])
            if channel.get("subscriber_count") else 0.0,
            engagement_pct,
        ),
        income_consistency=_consistency_from_views(p10, p50, p90, _videos_per_month),
        income_volatility=100.0 - _consistency_from_views(p10, p50, p90, _videos_per_month),
        tenure_months=_tenure_months(channel.get("published_at")),
        audience_size=channel.get("subscriber_count", 0) or 0,
        # REAL controversy signal from web search
        controversy_count=controversy["controversy_count"],
        risk_flag_count=len(controversy["risk_flags"]),
        # single-platform view (we only see YouTube) -> honest concentration flags
        platform_diversification=30.0,
        concentration_risk=70.0,
        platform_risk=50.0,
        # pre-screen: KYC assumed for the indicative score; bank/bureau still pending
        identity_verified=True,
        data_confidence=_clamp(45.0 + (metrics.get("videos_analyzed", 0) or 0) * 1.5, 45, 75),
        data_points=metrics.get("videos_analyzed", 0) or 0,
    )

    summary = {
        "source": "youtube_public",
        "channel": channel.get("name"),
        "handle": channel.get("handle"),
        "subscribers": channel.get("subscriber_count"),
        "country": channel.get("country"),
        "description": (channel.get("description") or "")[:600],
        "avg_views": metrics.get("avg_views"),
        "engagement_rate_pct": engagement_pct,
        "velocity_trend_pct": velocity,
        "upload_cadence_days": metrics.get("upload_cadence_days"),
        "videos_analyzed": metrics.get("videos_analyzed"),
        "niche": niche["niche"],
        "niche_source": niche.get("source"),
        # typical-month personal take-home (what the floor is built from), and the RPM behind it
        "estimated_monthly_income_usd": round(income["mid_inr"] / INR_PER_USD, 2),
        "effective_rpm_usd": income["streams"]["adsense"]["rpm_usd"],
        "income_estimate": income,
        "controversy": {"count": controversy["controversy_count"],
                        "checked": controversy["checked"],
                        "flags": controversy["risk_flags"]},
        "sentiment": sentiment,
        "brand_deals": brands,
        "pending_verification": ["KYC", "bank_income_via_AA", "credit_bureau"],
        "note": ("Income is a bottom-up estimate of personal take-home (AdSense + sponsorships + "
                 "affiliate − costs − tax) from public data, not verified. Pre-screen only."),
    }
    # `_inputs` lets a caller re-run the income arithmetic with more evidence
    # (e.g. Instagram brand posts) without fetching YouTube again. Not part of the API.
    return {"features": features, "summary": summary,
            "_inputs": {"data": data, "niche": niche["niche"], "brands": brands}}
