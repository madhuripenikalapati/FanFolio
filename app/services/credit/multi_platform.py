"""
Multi-platform creator signals -> credit features.

Builds on the YouTube pre-screen and enriches it with the creator's presence on
other platforms (TikTok, X, Instagram). The point is the CONCENTRATION signal:
with multiple platforms we can measure, for real, how dependent a creator is on
one platform (de-platforming risk) instead of hardcoding it.

Each extra platform is best-effort: fetched in parallel with a timeout, and if
it errors or times out (X free tier depleted, dead IG token, slow scrape) it is
simply left out — YouTube always carries the score.
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.services.collectors import apify
from app.services.credit.handle_discovery import discover_handles
from app.services.credit.income_estimate import estimate_income
from app.services.credit.youtube_signals import features_from_youtube

_INR_PER_USD = 83.0


async def _safe(coro, timeout: float):
    try:
        return await asyncio.wait_for(coro, timeout=timeout)
    except Exception:
        return {"error": "unavailable"}


def _clamp(x: float, lo=0.0, hi=100.0) -> float:
    return max(lo, min(hi, x))


async def features_from_creator(
    youtube_handle: str,
    instagram: str | None = None,
    tiktok: str | None = None,
    twitter: str | None = None,
    auto_discover: bool = True,
) -> dict[str, Any]:
    # 1. Base = real YouTube pre-screen (income, growth, engagement, controversy)
    base = await features_from_youtube(youtube_handle)
    if "error" in base:
        return base
    features, summary = base["features"], base["summary"]

    # 2. Discover missing handles (user can override by passing them)
    discovered = {}
    if auto_discover and not (instagram and tiktok and twitter):
        d = await discover_handles(summary.get("channel") or youtube_handle,
                                   None, youtube_handle=youtube_handle)
        discovered = d["handles"]
    instagram = instagram or discovered.get("instagram")
    tiktok = tiktok or discovered.get("tiktok")
    twitter = twitter or discovered.get("twitter")

    # TikTok has been banned in India since June 2020: an Indian creator's old
    # account there is neither a live audience nor a source of income.
    skipped: dict[str, str] = {}
    if tiktok and (summary.get("country") or "").upper() == "IN":
        tiktok, skipped["tiktok"] = None, "TikTok is banned in India"

    # 3. Fetch other platforms in parallel (best-effort)
    tiktok_data, twitter_data, ig_data = await asyncio.gather(
        _safe(apify.collect_tiktok(tiktok), 25) if tiktok else _noop(),
        _safe(apify.collect_twitter(summary.get("channel") or "", twitter), 20) if twitter else _noop(),
        # full IG scrape (followers + engagement) so we can compare health, not just reach
        _safe(apify.collect_instagram(instagram), 55) if instagram else _noop(),
    )

    # The full Instagram scrape is slow and sometimes times out. Follower count is
    # what tells us where the creator's main audience is, so fall back to the
    # light, followers-only call rather than silently dropping Instagram.
    if instagram and not (isinstance(ig_data, dict) and ig_data.get("followers_count")):
        ig_data = await _safe(apify.collect_instagram_light(instagram), 35)

    # 4. Build the cross-platform audience map (platform -> followers)
    audiences: dict[str, int] = {"youtube": int(summary.get("subscribers") or 0)}
    engagements: dict[str, float] = {"youtube": float(summary.get("engagement_rate_pct") or 0)}

    tt_metrics = tiktok_data.get("metrics", {}) if isinstance(tiktok_data, dict) else {}
    if tt_metrics.get("followers"):
        audiences["tiktok"] = int(tt_metrics["followers"])
    if isinstance(ig_data, dict) and not ig_data.get("error") and ig_data.get("followers_count"):
        audiences["instagram"] = int(ig_data["followers_count"])
        if ig_data.get("engagement_rate_pct"):
            engagements["instagram"] = float(ig_data["engagement_rate_pct"])
    tw_followers = (twitter_data.get("followers") or twitter_data.get("metrics", {}).get("followers")) \
        if isinstance(twitter_data, dict) else None
    if tw_followers:
        audiences["twitter"] = int(tw_followers)

    # 5. Real concentration / diversification from the follower distribution
    active = {k: v for k, v in audiences.items() if v > 0}
    total = sum(active.values()) or 1
    max_share = max(active.values()) / total if active else 1.0
    n = len(active)

    features.audience_size = total
    features.concentration_risk = round(max_share * 100)                       # 100 = all on one platform
    features.platform_diversification = round(_clamp((1 - max_share) * 100 + (n - 1) * 8))
    features.platform_risk = round(max_share * 90)                             # de-platforming exposure
    # NOTE: engagement_score stays the back-tested active-audience signal set by
    # features_from_youtube — we do NOT overwrite it with raw engagement rate
    # (back-testing showed raw rate points the wrong way).

    # ── Cross-platform HEALTH comparison ─────────────────────────────────────
    # Creators cross-post, so compare audience health across platforms. Healthy
    # on BOTH = income corroborated and more reliable; healthy on one and dead on
    # another = the reach is hollow / platform-specific risk.
    yt_health = round(_clamp(float(features.engagement_score)))               # YT active-audience (back-tested)
    ig_eng = None
    if isinstance(ig_data, dict):
        ig_eng = ig_data.get("engagement_rate_pct") or ig_data.get("metrics", {}).get("engagement_rate_pct")
    ig_health = round(_clamp(float(ig_eng) / 3.0 * 100.0)) if ig_eng else None  # IG ~3%+ = excellent

    cross = None
    if ig_health is not None:
        healths = {"youtube": yt_health, "instagram": ig_health}
        both_healthy = yt_health >= 50 and ig_health >= 50
        divergence = abs(yt_health - ig_health)
        if both_healthy:
            verdict = "Audience is healthy on both YouTube and Instagram — income is corroborated."
        elif divergence >= 35:
            weak = "Instagram" if ig_health < yt_health else "YouTube"
            verdict = f"Audience health diverges — weak on {weak}; reach there may be hollow."
        else:
            verdict = "Audience health is modest across platforms."
        cross = {"health": healths, "both_healthy": both_healthy,
                 "divergence": divergence, "verdict": verdict}
        # Corroboration across platforms raises our confidence in the read.
        if both_healthy:
            features.data_confidence = min(95.0, features.data_confidence + 8.0)

    summary["platforms"] = {
        "audiences": active,
        "active_count": n,
        "max_platform_share_pct": round(max_share * 100),
        "handles": {"youtube": youtube_handle, "instagram": instagram, "tiktok": tiktok, "twitter": twitter},
        "fetched": {
            "tiktok": bool(audiences.get("tiktok")),
            "instagram": bool(audiences.get("instagram")),
            "twitter": bool(audiences.get("twitter")),
        },
        "cross_platform_health": cross,
        "skipped": skipped,
    }

    # Income NUMBERS come only from the deterministic model in features_from_youtube.
    # The LLM + web read is kept for what public metrics can't see — creator type
    # (e.g. founder with company income) and streams that exist but can't be sized.
    # Its own rupee figures are kept as a labelled cross-check and never feed the score.
    inc = summary.get("income_estimate")
    gross_adsense_usd = (inc or {}).get("streams", {}).get("adsense", {}).get("base_inr", 0) / _INR_PER_USD
    llm = await _safe(estimate_income(summary, gross_adsense_usd), 22)
    if inc and isinstance(llm, dict) and llm.get("available"):
        inc["creator_type"] = llm.get("creator_type")
        inc["classification_reason"] = llm.get("classification_reason")
        inc["unquantified_streams"] = list(dict.fromkeys(
            inc["unquantified_streams"] + (llm.get("unquantified_streams") or [])))[:10]
        inc["llm_crosscheck"] = {"scenarios": llm.get("scenarios"), "confidence": llm.get("confidence"),
                                 "note": "LLM + web estimate, for comparison only. Not used in the score."}

    if inc:
        inc["scope"] = estimate_scope(active, inc.get("creator_type"), inc.get("classification_reason"))
        if inc["scope"]["main_income_elsewhere"]:
            inc["coverage"] = "partial"

    return {"features": features, "summary": summary}


def estimate_scope(audiences: dict[str, int], creator_type: str | None,
                   classification_reason: str | None) -> dict[str, Any]:
    """What the income estimate covers. It is built from YouTube alone, so say
    plainly when YouTube is evidently not where this person mainly earns — a low
    figure then means "we can't see their income", not "their income is low"."""
    reasons: list[str] = []
    primary = max(audiences, key=audiences.get) if audiences else "youtube"
    if primary != "youtube":
        reasons.append(f"Their largest audience is on {primary.capitalize()} "
                       f"({audiences[primary]:,} followers vs {audiences.get('youtube', 0):,} on YouTube)")
    if creator_type and creator_type != "youtube_first":
        reasons.append(classification_reason or f"Classified as {creator_type.replace('_', ' ')}")
    return {"covers": "youtube_only", "main_income_elsewhere": bool(reasons), "reasons": reasons}


async def _noop():
    return {"error": "not requested"}
