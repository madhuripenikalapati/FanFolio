from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.models.analysis import AnalysisStatus, CreatorAnalysis
from app.schemas.credit import CreditScoreRequest, CreditScoreResponse
from app.services.credit import (
    features_from_analysis,
    features_from_dict,
    score_creditworthiness,
)
from datetime import datetime, timezone

from app.services.credit import aa_samples, assessment_cache
from app.services.credit.bank_statement import analyze_statements
from app.services.credit.youtube_signals import features_from_youtube
from app.services.credit.multi_platform import features_from_creator
from app.services.credit.handle_discovery import discover_handles

router = APIRouter(prefix="/credit", tags=["credit"])

# In-memory consent store — SANDBOX ONLY (a real AA flow issues consent handles
# via an RBI-licensed AA and a registered FIU; this just simulates the handshake).
_AA_CONSENTS: dict[str, str] = {}


@router.post("/score", response_model=CreditScoreResponse)
async def score_from_features(request: CreditScoreRequest):
    """
    Score a creator's creditworthiness from lender-supplied features.

    Returns a 300-900 score, risk band, indicative PD, recommended credit
    limit (INR), risk-based pricing, decision, and adverse-action reason codes.
    Fully deterministic — no LLM in the scoring path.
    """
    payload = request.model_dump()
    requested_amount = payload.pop("requested_amount_inr", None)
    features = features_from_dict(payload)
    return score_creditworthiness(features, requested_amount_inr=requested_amount)


@router.post("/score/from-analysis/{analysis_id}", response_model=CreditScoreResponse)
async def score_from_analysis(
    analysis_id: str,
    requested_amount_inr: float | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    """
    Score creditworthiness by reusing a completed FanZFolio analysis — the
    signals the pipeline already collected are adapted into credit features.
    """
    try:
        aid = uuid.UUID(analysis_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid analysis_id")

    analysis = await db.get(CreatorAnalysis, aid)
    if not analysis:
        raise HTTPException(status_code=404, detail="Analysis not found")
    if analysis.status != AnalysisStatus.COMPLETED:
        raise HTTPException(
            status_code=409,
            detail=f"Analysis is '{analysis.status}', must be 'completed' to score.",
        )

    features = features_from_analysis(analysis)
    return score_creditworthiness(features, requested_amount_inr=requested_amount_inr)


# ─── Account Aggregator (SANDBOX simulation) ─────────────────────────────────

class AAConsentRequest(BaseModel):
    sample: str = "prime"          # prime | thin | over (sandbox profile)
    phone: str | None = None


class AAFetchRequest(BaseModel):
    consent_handle: str


class AARawRequest(BaseModel):
    """Analyze caller-supplied AA transactions directly (real FIP data path)."""
    transactions: list[dict]
    # The pre-screen's AdSense estimate for this creator, to compare with real YouTube payouts.
    estimated_adsense_monthly_inr: float | None = None


class YouTubeScoreRequest(BaseModel):
    handle: str                                  # @handle, channel URL, or channel id
    requested_amount_inr: float | None = None


@router.post("/score/from-youtube")
async def score_from_youtube(req: YouTubeScoreRequest):
    """
    Pre-screen a REAL creator from live public YouTube data (growth, engagement,
    views) -> floor model -> score. Income is an RPM estimate; KYC/bank/bureau
    are still pending (surfaced in the `youtube` summary).
    """
    result = await features_from_youtube(req.handle.strip())
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    scored = score_creditworthiness(result["features"], requested_amount_inr=req.requested_amount_inr)
    scored["youtube"] = result["summary"]
    return scored


class DiscoverRequest(BaseModel):
    youtube_handle: str


@router.post("/discover-handles")
async def discover_handles_endpoint(req: DiscoverRequest):
    """Auto-discover a creator's Instagram/TikTok/X handles for pre-fill."""
    from app.services.collectors import youtube
    data = await youtube.collect(req.youtube_handle.strip())
    if data.get("error"):
        raise HTTPException(status_code=404, detail=data["error"])
    ch = data.get("channel", {})
    return await discover_handles(ch.get("name") or req.youtube_handle,
                                  ch.get("description"), youtube_handle=req.youtube_handle.strip())


class CreatorScoreRequest(BaseModel):
    youtube_handle: str
    instagram: str | None = None
    tiktok: str | None = None
    twitter: str | None = None
    auto_discover: bool = True
    analyze: bool = True            # LLM narrative note (does not affect the score)
    requested_amount_inr: float | None = None
    refresh: bool = False           # ignore a stored assessment and run it again


def _assessment_complete(scored: dict) -> bool:
    """False when a source we looked for could not be read this time."""
    return not ((scored.get("youtube") or {}).get("platforms") or {}).get("unread")


@router.post("/score/from-creator")
async def score_from_creator(req: CreatorScoreRequest):
    """
    Multi-platform pre-screen: YouTube + (TikTok / X / Instagram, best-effort) ->
    real cross-platform concentration -> floor model -> score. Optionally adds an
    LLM analyst note (separate from the deterministic score).

    A finished, complete assessment is kept for 12 hours and served again at once;
    pass `refresh: true` to run it afresh. `assessed_at` / `from_store` say which.
    """
    async def run() -> dict:
        result = await features_from_creator(
            req.youtube_handle.strip(), instagram=req.instagram, tiktok=req.tiktok,
            twitter=req.twitter, auto_discover=req.auto_discover,
        )
        if "error" in result:
            raise HTTPException(status_code=404, detail=result["error"])
        scored = score_creditworthiness(result["features"], requested_amount_inr=req.requested_amount_inr)
        scored["youtube"] = result["summary"]
        if req.analyze:
            from app.services.credit.creator_analysis import analyze_creator
            scored["analysis"] = await analyze_creator(result["summary"], scored)
        return scored

    key = assessment_cache.make_key(req.youtube_handle, req.instagram, req.tiktok, req.twitter,
                                    req.auto_discover, req.analyze, req.requested_amount_inr)
    scored, at, from_store = await assessment_cache.get_or_compute(
        key, run, refresh=req.refresh, is_complete=_assessment_complete)
    return {**scored, "assessed_at": datetime.fromtimestamp(at, timezone.utc).isoformat(),
            "from_store": from_store}


@router.post("/aa/consent")
async def aa_consent(req: AAConsentRequest):
    """
    Simulate an AA consent request. A real flow redirects the user to their AA
    app to approve; here we auto-approve and return a handle + linked accounts.
    """
    sample = req.sample if req.sample in ("prime", "thin", "over") else "prime"
    handle = uuid.uuid4().hex
    _AA_CONSENTS[handle] = sample
    return {
        "mode": "SANDBOX_SIMULATION",
        "consent_handle": handle,
        "status": "APPROVED",
        "accounts": aa_samples.available_accounts(sample),
        "note": "Simulated consent. Production needs an RBI-licensed AA and a registered FIU.",
    }


@router.post("/aa/fetch")
async def aa_fetch(req: AAFetchRequest):
    """Fetch statements for an approved consent and derive verified income features."""
    sample = _AA_CONSENTS.get(req.consent_handle)
    if sample is None:
        raise HTTPException(status_code=404, detail="Unknown or expired consent_handle")
    transactions = aa_samples.generate_transactions(sample)
    analysis = analyze_statements(transactions)
    analysis["transactions_preview"] = transactions[-8:]
    return analysis


@router.post("/aa/analyze")
async def aa_analyze(req: AARawRequest):
    """Analyze real AA FIP transactions (deposit-account schema) directly."""
    if not req.transactions:
        raise HTTPException(status_code=400, detail="No transactions supplied")
    return analyze_statements(req.transactions, req.estimated_adsense_monthly_inr)
