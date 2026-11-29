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
from app.services.credit.income_model import INR_PER_USD, estimate_personal_income
from app.services.credit.instagram_signals import instagram_brand_activity
from app.services.credit.youtube_signals import collect_channel, features_from_youtube

_INR_PER_USD = 83.0

# A web-searched account must have at least this audience to be believed.
_MIN_SEARCHED_AUDIENCE = 1_000
_MIN_SEARCHED_SHARE = 0.005        # ... and at least 0.5% of the YouTube subscriber count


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
    # 1. The YouTube channel first: everything else hangs off it.
    data = await collect_channel(youtube_handle)
    if data.get("error"):
        return {"error": data["error"]}
    channel = data.get("channel", {}) or {}
    channel_name = channel.get("name") or youtube_handle
    in_india = (channel.get("country") or "").upper() == "IN"

    # 2. Two strands run side by side from here, because the slowest step by far is
    #    reading Instagram (35-50s) and neither strand needs the other:
    #      a) the YouTube signals (sentiment, sponsors, niche, reputation, income)
    #      b) finding the creator's other platforms and reading them
    async def other_platforms() -> dict[str, Any]:
        ig, tt, tw = instagram, tiktok, twitter
        skipped: dict[str, str] = {}
        # where each handle came from: "given" by the caller, or how discovery found it
        origin: dict[str, str | None] = {"instagram": "given" if ig else None, "tiktok": "given" if tt else None,
                                         "twitter": "given" if tw else None}
        try:
            if auto_discover and not (ig and tt and tw):
                d = await discover_handles(channel_name, channel.get("description"), youtube_handle=youtube_handle)
                found, src = d["handles"], d["source"]
                if not ig: ig, origin["instagram"] = found.get("instagram"), src.get("instagram")
                if not tt: tt, origin["tiktok"] = found.get("tiktok"), src.get("tiktok")
                if not tw: tw, origin["twitter"] = found.get("twitter"), src.get("twitter")
        except Exception:
            pass                                    # discovery is best-effort
        # TikTok has been banned in India since June 2020: an Indian creator's old
        # account there is neither a live audience nor a source of income.
        if tt and in_india:
            tt, skipped["tiktok"] = None, "TikTok is banned in India"
        tt_data, tw_data, ig_d = await asyncio.gather(
            _safe(apify.collect_tiktok(tt), 25) if tt else _noop(),
            _safe(apify.collect_twitter(channel_name, tw), 20) if tw else _noop(),
            # full IG scrape (followers + posts) for audience health and brand posts
            _safe(apify.collect_instagram(ig), 80) if ig else _noop(),
        )
        # Follower count tells us where the creator's main audience is. If the read
        # came back without it, get it with the light, followers-only call — and keep
        # any posts we did get rather than throwing them away.
        no_credit = isinstance(ig_d, dict) and ig_d.get("reason") == "out_of_credit"   # a second call would fail too
        if ig and not no_credit and not (isinstance(ig_d, dict) and ig_d.get("followers_count")):
            light = await _safe(apify.collect_instagram_light(ig), 35)
            if isinstance(ig_d, dict) and ig_d.get("recent_media") and isinstance(light, dict):
                ig_d["followers_count"] = light.get("followers_count")
            else:
                ig_d = light
        # An account found only by web search, with a tiny audience next to the
        # YouTube channel, is far more likely someone else's than a real second
        # home. Drop it and say so, rather than fold a stranger's numbers in.
        subs = int(channel.get("subscriber_count") or 0)
        floor = max(_MIN_SEARCHED_AUDIENCE, subs * _MIN_SEARCHED_SHARE)

        def followers(p: str, data) -> int | None:
            if not isinstance(data, dict) or data.get("error"):
                return None
            if p == "tiktok":
                return (data.get("metrics") or {}).get("followers")
            if p == "twitter":
                return data.get("followers") or (data.get("metrics") or {}).get("followers")
            return data.get("followers_count")

        def keep(p: str, handle, data):
            n = followers(p, data)
            if handle and origin.get(p) == "search" and n is not None and n < floor:
                skipped[p] = (f"@{handle} was found by web search but has only {int(n):,} followers, "
                              f"so it is probably not their account")
                return None, {"error": "not used"}
            return handle, data

        ig, ig_d = keep("instagram", ig, ig_d)
        tt, tt_data = keep("tiktok", tt, tt_data)
        tw, tw_data = keep("twitter", tw, tw_data)
        return {"instagram": ig, "tiktok": tt, "twitter": tw, "skipped": skipped, "origin": origin,
                "tiktok_data": tt_data, "twitter_data": tw_data, "ig_data": ig_d}

    others_task = asyncio.create_task(other_platforms())
    base = await features_from_youtube(youtube_handle, data=data)
    if "error" in base:
        others_task.cancel()
        return base
    features, summary = base["features"], base["summary"]

    # The LLM + web cross-check needs only the YouTube summary, so it starts now and
    # runs while Instagram is still being read.
    adsense_usd = ((summary.get("income_estimate") or {}).get("streams", {})
                   .get("adsense", {}).get("base_inr", 0)) / _INR_PER_USD
    llm_task = asyncio.create_task(_safe(estimate_income(summary, adsense_usd), 22))

    other = await others_task
    instagram, tiktok, twitter, skipped = other["instagram"], other["tiktok"], other["twitter"], other["skipped"]
    tiktok_data, twitter_data, ig_data = other["tiktok_data"], other["twitter_data"], other["ig_data"]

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
        # how each handle was found: "youtube_links" / "description" (the creator's own), "search", or "given"
        "handle_source": {p: o for p, o in (other.get("origin") or {}).items() if o},
        # sources we looked for but could not read this time (the result is then incomplete)
        # (a handle that was read and simply has no audience is not "unread")
        "unread": [p for p, h, d in (("instagram", instagram, ig_data), ("tiktok", tiktok, tiktok_data))
                   if h and (not isinstance(d, dict) or d.get("error"))],
        # why, when known: "out_of_credit" means retrying won't help until the data account is topped up
        "unread_reasons": {p: d["reason"] for p, d in (("instagram", ig_data), ("tiktok", tiktok_data))
                           if isinstance(d, dict) and d.get("error") and d.get("reason")},
    }

    # Instagram brand posts. For many creators this, not YouTube, is the main income.
    # Read how often they post paid promotions and how many people see them, then
    # re-run the same income arithmetic with that added as a stream.
    have_posts = isinstance(ig_data, dict) and bool(ig_data.get("recent_media"))
    ig_activity = (await _safe(instagram_brand_activity(ig_data, channel_name), 20)
                   if have_posts else None)
    llm = await llm_task
    raw = base.get("_inputs")
    if raw and isinstance(ig_activity, dict) and ig_activity.get("available"):
        income = estimate_personal_income(raw["data"], raw["niche"], raw["brands"], instagram=ig_activity)
        features.monthly_income_usd_p10 = round(income["low_inr"] / INR_PER_USD, 2)
        features.monthly_income_usd_p50 = round(income["mid_inr"] / INR_PER_USD, 2)
        features.monthly_income_usd_p90 = round(income["high_inr"] / INR_PER_USD, 2)
        summary["income_estimate"] = income
        summary["estimated_monthly_income_usd"] = round(income["mid_inr"] / INR_PER_USD, 2)
    elif instagram and summary.get("income_estimate"):
        unread = summary["platforms"]["unread"]
        reader_failed = have_posts            # posts arrived but could not be classified
        if reader_failed and "instagram" not in unread:
            unread.append("instagram")
        summary["income_estimate"]["unquantified_streams"].insert(
            0, "Instagram brand posts (their posts could not be read this time)"
            if "instagram" in unread else "Instagram brand posts (no public posts to read)")

    # Income NUMBERS come only from the deterministic model in features_from_youtube.
    # The LLM + web read is kept for what public metrics can't see — creator type
    # (e.g. founder with company income) and streams that exist but can't be sized.
    # Its own rupee figures are kept as a labelled cross-check and never feed the score.
    inc = summary.get("income_estimate")
    if inc and isinstance(llm, dict) and llm.get("available"):
        inc["creator_type"] = llm.get("creator_type")
        inc["classification_reason"] = llm.get("classification_reason")
        inc["unquantified_streams"] = list(dict.fromkeys(
            inc["unquantified_streams"] + (llm.get("unquantified_streams") or [])))[:10]
        inc["llm_crosscheck"] = {"scenarios": llm.get("scenarios"), "confidence": llm.get("confidence"),
                                 "note": "LLM + web estimate, for comparison only. Not used in the score."}

    if inc:
        inc["scope"] = estimate_scope(active, inc.get("creator_type"), inc.get("classification_reason"),
                                      priced=inc.get("platforms_priced") or ["youtube"])
        if inc["scope"]["main_income_elsewhere"]:
            inc["coverage"] = "partial"

    return {"features": features, "summary": summary}


def estimate_scope(audiences: dict[str, int], creator_type: str | None,
                   classification_reason: str | None, priced: list[str] | None = None) -> dict[str, Any]:
    """What the income estimate covers. It is built only from the platforms we can
    price, so say plainly when the person evidently earns mainly somewhere else —
    a low figure then means "we can't see their income", not "their income is low"."""
    priced = priced or ["youtube"]
    reasons: list[str] = []
    primary = max(audiences, key=audiences.get) if audiences else "youtube"
    if primary not in priced:
        reasons.append(f"Their largest audience is on {primary.capitalize()} "
                       f"({audiences[primary]:,} followers vs {audiences.get('youtube', 0):,} on YouTube)")
    # a creator whose own channels are their business is covered once those channels are priced
    covered_types = {"youtube_first"} | ({"instagram_first"} if "instagram" in priced else set())
    if creator_type and creator_type not in covered_types:
        reasons.append(classification_reason or f"Classified as {creator_type.replace('_', ' ')}")
    return {"covers": "_and_".join(priced) + "_only" if len(priced) == 1 else "_and_".join(priced),
            "priced_platforms": priced,
            "main_income_elsewhere": bool(reasons), "reasons": reasons}


async def _noop():
    return {"error": "not requested"}
