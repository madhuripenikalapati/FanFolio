import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import get_current_user
from app.core.utils import normalize_channel_input
from app.db.session import get_db
from app.models.analysis import CreatorAnalysis
from app.models.creator import Creator
from app.schemas.analysis import AnalysisJobOut, AnalysisResultOut
from app.models.user import User
from app.schemas.creator import AnalyzeRequest
from app.services import analyzer

router = APIRouter()


@router.post("/analyze", response_model=AnalysisJobOut, status_code=202)
async def analyze_creator(
    request: AnalyzeRequest,
    background_tasks: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Submit a creator for AI analysis. Returns immediately with an analysis_id.
    Poll **GET /creators/analysis/{analysis_id}** for results.

    **Cooldown gate (CIBIL-like)**
    Once a channel has a completed analysis it cannot be re-analyzed for
    `ANALYSIS_COOLDOWN_DAYS` days (default 90, set via env).
    Returns **HTTP 429** with `cooldown_until` if the channel is locked.

    **Deduplication**
    If the same channel already has a pending/processing run, the existing
    `analysis_id` is returned immediately — no duplicate job is launched.

    `channel_input` accepts:
    - Full URL  : `https://www.youtube.com/@VarunMayya`
    - Handle    : `@VarunMayya`
    - Channel ID: `UCxxxxxxxxxxxxxxxx`
    """
    handle_norm = normalize_channel_input(request.channel_input)

    # ── 1. Look up existing Creator by normalised handle ─────────────────────
    row = await db.execute(
        select(Creator).where(Creator.handle_normalized == handle_norm)
    )
    existing: Creator | None = row.scalar_one_or_none()

    # ── 2. Cooldown enforcement ───────────────────────────────────────────────
    if existing and existing.analysis_cooldown_until:
        now = datetime.now(timezone.utc)
        if existing.analysis_cooldown_until > now:
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "ANALYSIS_COOLDOWN_ACTIVE",
                    "message": (
                        f"This channel was analyzed recently. "
                        f"Re-analysis is locked for {settings.analysis_cooldown_days} days "
                        f"after a completed report."
                    ),
                    "channel": handle_norm,
                    "cooldown_until": existing.analysis_cooldown_until.isoformat(),
                    "cooldown_days": settings.analysis_cooldown_days,
                },
            )

    # ── 3. Deduplication — reuse any in-progress run ─────────────────────────
    if existing:
        active_row = await db.execute(
            select(CreatorAnalysis)
            .where(CreatorAnalysis.creator_id == existing.id)
            .where(CreatorAnalysis.status.in_(["pending", "processing"]))
            .order_by(CreatorAnalysis.created_at.desc())
            .limit(1)
        )
        active: CreatorAnalysis | None = active_row.scalar_one_or_none()
        if active:
            return AnalysisJobOut(
                analysis_id=str(active.id),
                creator_id=str(existing.id),
                status=active.status,
                message=(
                    "Analysis already in progress. "
                    "Poll /analysis/{analysis_id} for results."
                ),
            )

    # ── 4. Create or reuse Creator record ────────────────────────────────────
    if existing:
        creator_id = existing.id
        # Back-fill user_id if this creator was created before auth was added
        if not existing.user_id:
            existing.user_id = current_user.id
        # Update social handles (latest submission wins)
        existing.instagram_username = request.instagram_username or existing.instagram_username
        existing.twitter_handle = request.twitter_handle or existing.twitter_handle
        existing.tiktok_handle = request.tiktok_handle or existing.tiktok_handle
        existing.facebook_url = request.facebook_url or existing.facebook_url
        existing.linkedin_url = request.linkedin_url or existing.linkedin_url
    else:
        creator_id = uuid.uuid4()
        db.add(Creator(
            id=creator_id,
            handle_normalized=handle_norm,
            user_id=current_user.id,
            instagram_username=request.instagram_username,
            twitter_handle=request.twitter_handle,
            tiktok_handle=request.tiktok_handle,
            facebook_url=request.facebook_url,
            linkedin_url=request.linkedin_url,
        ))

    # ── 5. Create Analysis record ─────────────────────────────────────────────
    analysis_id = uuid.uuid4()
    db.add(CreatorAnalysis(id=analysis_id, creator_id=creator_id, status="pending"))
    await db.commit()

    # ── 6. Kick off background pipeline ──────────────────────────────────────
    upcoming_video_dict = (
        request.upcoming_video.model_dump() if request.upcoming_video else None
    )
    background_tasks.add_task(
        analyzer.run_analysis,
        analysis_id=str(analysis_id),
        creator_id=str(creator_id),
        channel_input=request.channel_input,
        instagram_username=request.instagram_username,
        twitter_handle=request.twitter_handle,
        tiktok_handle=request.tiktok_handle,
        linkedin_url=request.linkedin_url,
        facebook_url=request.facebook_url,
        upcoming_video=upcoming_video_dict,
    )

    return AnalysisJobOut(
        analysis_id=str(analysis_id),
        creator_id=str(creator_id),
        status="pending",
    )


@router.get("/analysis/{analysis_id}", response_model=AnalysisResultOut)
async def get_analysis(
    analysis_id: str,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Poll this endpoint for analysis results.
    Status lifecycle: `pending` → `processing` → `completed` | `failed`
    """
    analysis = await db.get(CreatorAnalysis, uuid.UUID(analysis_id))
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")

    return AnalysisResultOut(
        analysis_id=str(analysis.id),
        creator_id=str(analysis.creator_id),
        status=analysis.status,
        upcoming_video=analysis.upcoming_video,
        youtube_data=analysis.youtube_data,
        instagram_data=analysis.instagram_data,
        twitter_data=analysis.twitter_data,
        facebook_data=analysis.facebook_data,
        trends_data=analysis.trends_data,
        news_data=analysis.news_data,
        social_data=analysis.social_data,
        life_events=analysis.life_events,
        controversy_signals=analysis.controversy_signals,
        scores=analysis.scores,
        forecast=analysis.forecast,
        revenue_proxy=analysis.revenue_proxy,
        narrative=analysis.narrative,
        underwriting_report=analysis.underwriting_report,
        error=analysis.error,
        created_at=analysis.created_at,
        updated_at=analysis.updated_at,
    )


@router.get("/analysis/{analysis_id}/report")
async def get_underwriting_report(
    analysis_id: str,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Returns the full structured AI Underwriting Report for a completed analysis.
    Drives the investor-facing report UI directly.
    """
    analysis = await db.get(CreatorAnalysis, uuid.UUID(analysis_id))
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    if analysis.status in ("pending", "processing"):
        raise HTTPException(
            status_code=202,
            detail=f"Analysis {analysis.status} — poll again shortly.",
        )
    if analysis.status == "failed":
        raise HTTPException(
            status_code=500,
            detail=f"Analysis failed: {analysis.error}",
        )
    if not analysis.underwriting_report:
        raise HTTPException(
            status_code=404,
            detail="Underwriting report not yet generated for this analysis.",
        )
    return analysis.underwriting_report
