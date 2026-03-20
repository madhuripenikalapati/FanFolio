import asyncio
import uuid

from app.db.session import AsyncSessionLocal
from app.models.analysis import AnalysisStatus, CreatorAnalysis
from app.models.creator import Creator
from app.services import llm, prediction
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

            # --- Step 3: LLM synthesis (rules scores + LLM narrative) ---
            all_signals = {
                "youtube": youtube_data,
                "google_trends": trends_data,
                "news": news_data,
                "instagram": instagram_data,
                "social": social_data,
            }

            llm_result = await _safe(llm.synthesize, creator_name, all_signals)
            rules_scores = llm_result.get("scores", {})

            # --- Step 4: Signal quality (needed for blend weight) ---
            signal_quality = llm.compute_signal_quality(
                youtube_data=youtube_data,
                instagram_data=instagram_data,
                trends_data=trends_data,
                news_data=news_data,
                social_data=social_data,
                synthesis_method=llm_result.get("synthesis_method", "rules_based"),
            )
            overall_confidence = signal_quality.get("overall_confidence", 50)

            # --- Step 5: LLM-as-judge for score adjustments ---
            llm_judgment = await _safe(llm.llm_judge, creator_name, rules_scores, all_signals)

            # --- Step 6: Dynamic blend ---
            blend = prediction.compute_blend_weight(overall_confidence)
            blended_result = prediction.blend_scores(rules_scores, llm_judgment, blend)

            # --- Step 7: Regression on video view trajectory ---
            regression = prediction.compute_regression(youtube_data.get("recent_videos", []))

            # --- Step 8: Final prediction ---
            pred = prediction.build_prediction(
                regression=regression,
                blended_result=blended_result,
                llm_judgment=llm_judgment,
                youtube_data=youtube_data,
                blend=blend,
            )

            # --- Step 9: Revenue proxy (uses blended scores) ---
            revenue_proxy = llm.compute_revenue_proxy(youtube_data, blended_result["scores"])

            # --- Step 10: Persist ---
            analysis.youtube_data = youtube_data
            analysis.instagram_data = instagram_data
            analysis.trends_data = trends_data
            analysis.news_data = news_data
            analysis.social_data = social_data
            analysis.life_events = {"events": llm_result.get("life_events", [])}
            analysis.controversy_signals = {"signals": llm_result.get("controversy_signals", [])}
            analysis.scores = blended_result["scores"]
            analysis.forecast = pred
            analysis.revenue_proxy = revenue_proxy
            analysis.narrative = llm_result.get("narrative")
            analysis.signal_quality = signal_quality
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


