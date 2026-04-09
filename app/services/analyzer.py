import asyncio
import uuid

from app.db.session import AsyncSessionLocal
from app.models.analysis import AnalysisStatus, CreatorAnalysis
from app.models.creator import Creator
from app.services import llm
from app.services.collectors import apify, google_trends, instagram, news, youtube


async def run_analysis(
    analysis_id: str,
    creator_id: str,
    channel_input: str,
    instagram_username: str | None,
    twitter_handle: str | None,
    tiktok_handle: str | None,
    linkedin_url: str | None,
) -> None:
    """
    Full analysis pipeline — runs all collectors in parallel, synthesizes with LLM,
    and persists results. Runs as a background task with its own DB session.
    """
    async with AsyncSessionLocal() as db:
        analysis = await db.get(CreatorAnalysis, uuid.UUID(analysis_id))
        if not analysis:
            return

        try:
            analysis.status = AnalysisStatus.PROCESSING
            await db.commit()

            # --- Step 1: YouTube first to resolve creator name ---
            youtube_data = await _safe(youtube.collect, channel_input)
            creator_name = (
                youtube_data.get("channel", {}).get("name") or channel_input
            )

            # Update creator record with resolved info
            creator = await db.get(Creator, uuid.UUID(creator_id))
            if creator:
                channel = youtube_data.get("channel", {})
                creator.name = channel.get("name") or creator.name
                creator.handle = channel.get("handle") or creator.handle
                creator.thumbnail_url = channel.get("thumbnail_url") or creator.thumbnail_url
                await db.commit()

            # --- Step 2: Run remaining collectors in parallel ---
            (
                trends_data,
                news_data,
                instagram_data,
                social_data,
            ) = await asyncio.gather(
                _safe(google_trends.collect, creator_name),
                _safe(news.collect, creator_name),
                _safe(instagram.collect, instagram_username),
                _safe(
                    apify.collect,
                    creator_name,
                    twitter_handle=twitter_handle,
                    tiktok_handle=tiktok_handle,
                    linkedin_url=linkedin_url,
                ),
            )

            # --- Step 3: LLM synthesis ---
            all_signals = {
                "youtube": youtube_data,
                "google_trends": trends_data,
                "news": news_data,
                "instagram": instagram_data,
                "social": social_data,
            }

            llm_result = await _safe(llm.synthesize, creator_name, all_signals)

            # --- Step 4: Revenue proxy ---
            revenue_proxy = llm.compute_revenue_proxy(youtube_data)

            # --- Step 5: Final P10/P50/P90 forecast with LLM adjustments + timeframes ---
            forecast = _build_forecast(youtube_data, llm_result)

            # --- Step 6: 180-day revenue scenarios ---
            revenue_proxy["scenarios_180d"] = _build_revenue_scenarios_180d(revenue_proxy, forecast)

            # --- Step 7: Confidence score ---
            scores = llm_result.get("scores", {})
            confidence = _compute_confidence(youtube_data, instagram_data, trends_data, news_data, social_data)
            scores["confidence_score"] = confidence["confidence_score"]
            scores["data_points_count"] = confidence["data_points_count"]
            scores["synthesis_method"] = llm_result.get("synthesis_method", "unknown")
            scores["enriched"] = llm_result.get("enriched", {})

            # --- Step 8: Persist ---
            analysis.youtube_data = youtube_data
            analysis.instagram_data = instagram_data
            analysis.trends_data = trends_data
            analysis.news_data = news_data
            analysis.social_data = social_data
            analysis.life_events = {"events": llm_result.get("life_events", [])}
            analysis.controversy_signals = {"signals": llm_result.get("controversy_signals", [])}
            analysis.scores = scores
            analysis.forecast = forecast
            analysis.revenue_proxy = revenue_proxy
            analysis.narrative = llm_result.get("narrative")
            analysis.status = AnalysisStatus.COMPLETED
            await db.commit()

        except Exception as e:
            analysis.status = AnalysisStatus.FAILED
            analysis.error = str(e)
            await db.commit()
            raise


async def _safe(fn, *args, **kwargs):
    """Run a collector and return error dict instead of raising."""
    try:
        return await fn(*args, **kwargs)
    except Exception as e:
        return {"error": str(e)}


def _build_forecast(youtube_data: dict, llm_result: dict) -> dict:
    metrics = youtube_data.get("metrics", {})
    adjustment = llm_result.get("forecast_adjustment", {})

    p10 = metrics.get("p10_views", 0)
    p50 = metrics.get("p50_views", 0)
    p90 = metrics.get("p90_views", 0)
    cadence = metrics.get("upload_cadence_days", 7) or 7

    p10_mult = adjustment.get("p10_multiplier", 1.0)
    p50_mult = adjustment.get("p50_multiplier", 1.0)
    p90_mult = adjustment.get("p90_multiplier", 1.0)

    p10_adj = round(p10 * p10_mult)
    p50_adj = round(p50 * p50_mult)
    p90_adj = round(p90 * p90_mult)

    timeframes = {}
    for days in [30, 90, 180]:
        videos_in_period = max(1, round(days / cadence))
        timeframes[f"{days}d"] = {
            "p10": p10_adj * videos_in_period,
            "p50": p50_adj * videos_in_period,
            "p90": p90_adj * videos_in_period,
        }

    return {
        "base": {"p10": p10, "p50": p50, "p90": p90},
        "adjusted": {"p10": p10_adj, "p50": p50_adj, "p90": p90_adj},
        "timeframes": timeframes,
        "adjustment_reasoning": adjustment.get("reasoning"),
        "risk_flags": llm_result.get("risk_flags", []),
        "bullish_signals": llm_result.get("bullish_signals", []),
        "signal_flags": llm_result.get("signal_flags", {"trend": [], "social": []}),
    }


def _build_revenue_scenarios_180d(revenue_proxy: dict, forecast: dict) -> dict:
    cpm = revenue_proxy.get("long_form", {}).get("adsense_cpm_usd", 2.5)
    tf_180 = forecast.get("timeframes", {}).get("180d", {})

    def est_revenue(views: int) -> float:
        return round((views / 1000) * cpm, 2)

    p10_views = tf_180.get("p10", 0)
    p50_views = tf_180.get("p50", 0)
    p90_views = tf_180.get("p90", 0)

    return {
        "low": {
            "views": p10_views,
            "adsense_revenue_usd": est_revenue(p10_views),
            "description": "Assumes -30% below trend. Slowed uploads, algorithm shift, or topic fatigue.",
        },
        "base": {
            "views": p50_views,
            "adsense_revenue_usd": est_revenue(p50_views),
            "description": "Trend-line forecast. Current cadence and engagement maintained.",
        },
        "high": {
            "views": p90_views,
            "adsense_revenue_usd": est_revenue(p90_views),
            "description": "Viral breakout or new product launch collab. +50% above trend.",
        },
    }


def _compute_confidence(
    youtube_data: dict,
    instagram_data: dict,
    trends_data: dict,
    news_data: dict,
    social_data: dict,
) -> dict:
    sources_ok = 0
    data_points = 0

    if not youtube_data.get("error"):
        sources_ok += 1
        videos = len(youtube_data.get("recent_videos", []))
        data_points += videos * 5 + 10  # ~5 metrics per video + channel stats

    if not instagram_data.get("error"):
        sources_ok += 1
        media = len(instagram_data.get("recent_media", []))
        data_points += media * 3 + 5

    if not trends_data.get("error"):
        sources_ok += 1
        data_points += len(trends_data.get("history", [])) + 5

    if not news_data.get("error"):
        sources_ok += 1
        data_points += len(news_data.get("articles", []))

    twitter = social_data.get("twitter", {})
    tiktok = social_data.get("tiktok", {})
    linkedin = social_data.get("linkedin", {})

    if twitter and not twitter.get("error"):
        sources_ok += 1
        data_points += twitter.get("tweets_fetched", 0) * 3

    if tiktok and not tiktok.get("error"):
        sources_ok += 1
        data_points += 10

    if linkedin and not linkedin.get("error"):
        sources_ok += 1
        data_points += 5

    # 40% base confidence + up to 60% from source coverage (7 sources)
    confidence_score = min(99, round(40 + (sources_ok / 7) * 60))

    return {"confidence_score": confidence_score, "data_points_count": data_points}
