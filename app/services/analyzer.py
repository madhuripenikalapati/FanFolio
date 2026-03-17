import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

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
    db: AsyncSession,
) -> None:
    """
    Full analysis pipeline — runs all collectors in parallel, synthesizes with LLM,
    and persists results. Designed to run as a background task.
    """
    analysis = await db.get(CreatorAnalysis, analysis_id)
    if not analysis:
        return

    try:
        analysis.status = AnalysisStatus.PROCESSING
        await db.commit()

        # --- Step 1: Run all collectors in parallel ---
        (
            youtube_data,
            trends_data,
        ) = await asyncio.gather(
            youtube.collect(channel_input),
            _safe(google_trends.collect, _creator_name_from_youtube(youtube_data=None, channel_input=channel_input)),
        )

        # Resolve creator name from YouTube data for downstream collectors
        creator_name = (
            youtube_data.get("channel", {}).get("name") or channel_input
        )

        # Update creator record with resolved info
        creator = await db.get(Creator, creator_id)
        if creator:
            channel = youtube_data.get("channel", {})
            creator.name = channel.get("name") or creator.name
            creator.handle = channel.get("handle") or creator.handle
            creator.thumbnail_url = channel.get("thumbnail_url") or creator.thumbnail_url
            await db.commit()

        # Now run remaining collectors with real creator name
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

        # --- Step 2: LLM synthesis ---
        all_signals = {
            "youtube": youtube_data,
            "google_trends": trends_data,
            "news": news_data,
            "instagram": instagram_data,
            "social": social_data,
        }

        llm_result = await _safe(llm.synthesize, creator_name, all_signals)

        # --- Step 3: Revenue proxy ---
        revenue_proxy = llm.compute_revenue_proxy(
            youtube_data, llm_result.get("scores", {})
        )

        # --- Step 4: Final P10/P50/P90 forecast with LLM adjustments ---
        forecast = _build_forecast(youtube_data, llm_result)

        # --- Step 5: Persist ---
        analysis.youtube_data = youtube_data
        analysis.instagram_data = instagram_data
        analysis.trends_data = trends_data
        analysis.news_data = news_data
        analysis.social_data = social_data
        analysis.life_events = {"events": llm_result.get("life_events", [])}
        analysis.controversy_signals = {"signals": llm_result.get("controversy_signals", [])}
        analysis.scores = llm_result.get("scores")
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


def _creator_name_from_youtube(youtube_data, channel_input: str) -> str:
    if youtube_data:
        return youtube_data.get("channel", {}).get("name") or channel_input
    return channel_input


def _build_forecast(youtube_data: dict, llm_result: dict) -> dict:
    metrics = youtube_data.get("metrics", {})
    adjustment = llm_result.get("forecast_adjustment", {})

    p10 = metrics.get("p10_views", 0)
    p50 = metrics.get("p50_views", 0)
    p90 = metrics.get("p90_views", 0)

    p10_mult = adjustment.get("p10_multiplier", 1.0)
    p50_mult = adjustment.get("p50_multiplier", 1.0)
    p90_mult = adjustment.get("p90_multiplier", 1.0)

    return {
        "base": {"p10": p10, "p50": p50, "p90": p90},
        "adjusted": {
            "p10": round(p10 * p10_mult),
            "p50": round(p50 * p50_mult),
            "p90": round(p90 * p90_mult),
        },
        "adjustment_reasoning": adjustment.get("reasoning"),
        "risk_flags": llm_result.get("risk_flags", []),
        "bullish_signals": llm_result.get("bullish_signals", []),
    }
