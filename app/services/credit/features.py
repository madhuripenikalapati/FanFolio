"""
Normalized credit features — the single input contract for the scoring engine.

Organized around the 5 Cs of credit (Character, Capacity, Capital, Collateral,
Conditions) plus the operational layers a real lender runs underneath them
(KYC/identity, fraud, bank cash-flow). Every field has a neutral default so a
partial file still scores — a factor with no data goes neutral and drags down
`data_confidence` instead of breaking the decision.

Two ways to build features:
  * `features_from_analysis(analysis)` — adapt a completed FanZFolio
    CreatorAnalysis (fills the creator-income side from signals we already have).
  * `features_from_dict(payload)` — a lender posts raw features directly
    (income via Account Aggregator, score via bureau pull, KYC result, etc.).
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Any


@dataclass
class CreditFeatures:
    # ── CHARACTER ────────────────────────────────────────────────────────────
    bureau_score: int | None = None          # CIBIL/CRIF 300-900; None = new-to-credit
    bureau_defaults: int = 0                  # past defaults / write-offs on file
    bureau_enquiries_6m: int = 0              # hard enquiries last 6 months (credit hunger)
    months_since_last_default: int | None = None
    controversy_count: int = 0               # active brand-safety / controversy signals
    risk_flag_count: int = 0                 # pipeline-raised risk flags
    tenure_months: int | None = None         # operating history / channel age
    audience_size: int = 0

    # ── CAPACITY (ability to repay) ──────────────────────────────────────────
    # Creator income proxy (monthly, USD) — conservative, from platform signals.
    monthly_income_usd_p10: float = 0.0       # reliable floor (bad months)
    monthly_income_usd_p50: float = 0.0       # typical month
    monthly_income_usd_p90: float = 0.0       # good months
    income_consistency: float = 50.0          # 0-100 steadier earnings (good)
    income_volatility: float = 50.0           # 0-100 more erratic (bad)
    growth_trend_pct: float = 0.0
    growth_score: float = 50.0
    engagement_score: float = 50.0            # 0-100 audience loyalty (protects income floor)
    # Bank-verified income & obligations (INR) — from Account Aggregator / statements.
    bank_verified_monthly_income_inr: float | None = None  # overrides proxy if present
    monthly_obligations_inr: float | None = None           # existing EMIs/rent/fixed -> FOIR
    bounce_count_6m: int | None = None                     # cheque/NACH bounces
    avg_daily_balance_inr: float | None = None
    net_monthly_surplus_inr: float | None = None           # income minus spends

    # ── CAPITAL (own skin / buffer) ──────────────────────────────────────────
    liquid_savings_inr: float | None = None
    net_worth_inr: float | None = None

    # ── COLLATERAL / security ────────────────────────────────────────────────
    is_secured: bool = False
    collateral_value_inr: float = 0.0
    has_guarantor: bool = False

    # ── CONDITIONS (the loan & the sector) ───────────────────────────────────
    platform_diversification: float = 50.0    # higher = spread across platforms (good)
    concentration_risk: float = 50.0          # higher = one-platform dependent (bad)
    platform_risk: float = 50.0               # higher = de-platforming exposure (bad)
    loan_purpose: str | None = None
    requested_tenure_months: int | None = None

    # ── IDENTITY / FRAUD (pre-score gates) ───────────────────────────────────
    identity_verified: bool = False           # KYC: PAN/Aadhaar verified
    fraud_flag_count: int = 0                 # identity mismatch, velocity, synthetic ID

    # ── DATA SUFFICIENCY ─────────────────────────────────────────────────────
    data_confidence: float = 50.0             # 0-100 how much we actually know
    data_points: int = 0

    # ── Context / labels (not scored) ────────────────────────────────────────
    creator_name: str | None = None
    niche: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _f(v: Any, default: float = 0.0) -> float:
    try:
        return default if v is None else float(v)
    except (TypeError, ValueError):
        return default


def _i(v: Any, default: int = 0) -> int:
    try:
        return default if v is None else int(v)
    except (TypeError, ValueError):
        return default


def features_from_dict(payload: dict[str, Any]) -> CreditFeatures:
    """Build features from a raw lender-supplied payload (partial is fine)."""
    valid = set(CreditFeatures.__dataclass_fields__)
    return CreditFeatures(**{k: v for k, v in payload.items() if k in valid})


def _tenure_months_from_youtube(youtube_data: dict[str, Any]) -> int | None:
    channel = youtube_data.get("channel", {}) if youtube_data else {}
    raw = channel.get("published_at") or channel.get("created_at")
    if not raw:
        return None
    dt = None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
            break
        except ValueError:
            dt = None
    if dt is None:
        return None
    return max(0, int(round((datetime.now(timezone.utc) - dt).days / 30.44)))


def features_from_analysis(analysis: Any) -> CreditFeatures:
    """
    Adapt a completed CreatorAnalysis into credit features. This fills only the
    creator-derived side (income proxy, stability, platform, reputation, tenure).
    Bureau / bank / KYC / collateral fields stay at their neutral defaults until
    a lender injects them — the engine degrades gracefully for those.
    """
    def pick(obj: Any, name: str) -> dict:
        val = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
        return val or {}

    scores = pick(analysis, "scores")
    revenue = pick(analysis, "revenue_proxy")
    forecast = pick(analysis, "forecast")
    controversy = pick(analysis, "controversy_signals")
    youtube_data = pick(analysis, "youtube_data")

    long_form = revenue.get("long_form", {}) if isinstance(revenue, dict) else {}
    p10 = _f(revenue.get("total_monthly_p10_usd")) or _f(long_form.get("monthly_adsense_p10_usd"))
    p50 = _f(revenue.get("total_monthly_p50_usd")) or _f(long_form.get("monthly_adsense_p50_usd"))
    p90 = _f(revenue.get("total_monthly_p90_usd")) or _f(long_form.get("monthly_adsense_p90_usd"))

    velocity = forecast.get("velocity", {}) if isinstance(forecast, dict) else {}
    channel = youtube_data.get("channel", {}) if isinstance(youtube_data, dict) else {}

    return CreditFeatures(
        monthly_income_usd_p10=p10,
        monthly_income_usd_p50=p50,
        monthly_income_usd_p90=p90,
        income_consistency=_f(scores.get("consistency"), 50.0),
        income_volatility=_f(scores.get("volatility"), 50.0),
        growth_trend_pct=_f(velocity.get("trend_pct")),
        growth_score=_f(scores.get("growth"), 50.0),
        engagement_score=_f(scores.get("engagement"), 50.0),
        platform_diversification=_f(scores.get("platform_diversification"), 50.0),
        concentration_risk=_f(scores.get("concentration_risk"), 50.0),
        platform_risk=_f(scores.get("platform_risk"), 50.0),
        tenure_months=_tenure_months_from_youtube(youtube_data),
        audience_size=_i(channel.get("subscriber_count")),
        controversy_count=len(controversy.get("signals", []) if isinstance(controversy, dict) else []),
        risk_flag_count=len(forecast.get("risk_flags", []) if isinstance(forecast, dict) else []),
        data_confidence=_f(scores.get("confidence_score"), 50.0),
        data_points=_i(scores.get("data_points_count")),
        creator_name=(channel.get("name") if isinstance(channel, dict) else None),
        niche=(revenue.get("niche_detected") if isinstance(revenue, dict) else None),
    )
