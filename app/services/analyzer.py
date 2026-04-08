import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from app.core.config import settings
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
    facebook_url: str | None = None,
    upcoming_video: dict | None = None,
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

            # Update creator record with resolved YouTube info
            creator = await db.get(Creator, uuid.UUID(creator_id))
            if creator:
                channel = youtube_data.get("channel", {})
                creator.name = channel.get("name") or creator.name
                creator.handle = channel.get("handle") or creator.handle
                creator.thumbnail_url = channel.get("thumbnail_url") or creator.thumbnail_url
                # Persist social handles that came with this run
                if instagram_username:
                    creator.instagram_username = instagram_username
                if twitter_handle:
                    creator.twitter_handle = twitter_handle
                if facebook_url:
                    creator.facebook_url = facebook_url
                if tiktok_handle:
                    creator.tiktok_handle = tiktok_handle
                if linkedin_url:
                    creator.linkedin_url = linkedin_url
                await db.commit()

            # --- Step 2: Run remaining collectors in parallel ---
            # Each platform gets its own collector call so the report can
            # reference per-platform data independently.
            (
                trends_data,
                news_data,
                instagram_data,
                twitter_data,
                facebook_data,
                social_data,
            ) = await asyncio.gather(
                _safe(google_trends.collect, creator_name),
                _safe(news.collect, creator_name),
                _safe(instagram.collect, instagram_username),
                _safe(apify.collect_twitter, creator_name, twitter_handle) if twitter_handle else _noop(),
                _safe(apify.collect_facebook, facebook_url) if facebook_url else _noop(),
                _safe(
                    apify.collect,
                    creator_name,
                    twitter_handle=twitter_handle,
                    tiktok_handle=tiktok_handle,
                    linkedin_url=linkedin_url,
                ),
            )

            # --- Step 3: LLM synthesis ---
            # All platform signals are fed to the LLM so the underwriting
            # report covers YouTube + Instagram + Twitter/X + Facebook.
            all_signals = {
                "youtube": youtube_data,
                "google_trends": trends_data,
                "news": news_data,
                "instagram": instagram_data,
                "twitter": twitter_data,
                "facebook": facebook_data,
                "social": social_data,
            }

            llm_result = await _safe(llm.synthesize, creator_name, all_signals)

            # --- Step 4: Revenue proxy ---
            revenue_proxy = llm.compute_revenue_proxy(
                youtube_data, llm_result.get("scores", {})
            )

            # --- Step 5: Final P10/P50/P90 forecast with LLM adjustments ---
            forecast = _build_forecast(youtube_data, llm_result)

            # --- Step 5.5: AI Underwriting Report ---
            underwriting_report = await _safe(
                llm.generate_underwriting_report,
                creator_name,
                all_signals,
                llm_result,
                revenue_proxy,
                forecast,
                upcoming_video,
            )

            # --- Step 6: Persist ---
            analysis.upcoming_video = upcoming_video
            analysis.youtube_data = youtube_data
            analysis.instagram_data = instagram_data
            analysis.twitter_data = twitter_data
            analysis.facebook_data = facebook_data
            analysis.trends_data = trends_data
            analysis.news_data = news_data
            analysis.social_data = social_data
            analysis.life_events = {"events": llm_result.get("life_events", [])}
            analysis.controversy_signals = {"signals": llm_result.get("controversy_signals", [])}
            analysis.scores = llm_result.get("scores")
            analysis.forecast = forecast
            analysis.revenue_proxy = revenue_proxy
            analysis.narrative = llm_result.get("narrative")
            analysis.underwriting_report = (
                underwriting_report
                if underwriting_report and "error" not in underwriting_report
                else None
            )
            analysis.status = AnalysisStatus.COMPLETED

            # ── Stamp cooldown on Creator (CIBIL-like lock) ────────────────
            creator = await db.get(Creator, uuid.UUID(creator_id))
            if creator:
                creator.analysis_cooldown_until = (
                    datetime.now(timezone.utc)
                    + timedelta(days=settings.analysis_cooldown_days)
                )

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


async def _noop():
    """Return None for collectors that are skipped (handle not provided)."""
    return None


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
