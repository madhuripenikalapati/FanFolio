from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class CreditScoreRequest(BaseModel):
    """
    Lender posts normalized features. Organized by the 5 Cs; every field is
    optional and defaults to a neutral value, so a partial file still scores.
    """
    # Character
    bureau_score: int | None = None
    bureau_defaults: int = 0
    bureau_enquiries_6m: int = 0
    months_since_last_default: int | None = None
    controversy_count: int = 0
    risk_flag_count: int = 0
    tenure_months: int | None = None
    audience_size: int = 0
    # Capacity
    monthly_income_usd_p10: float = 0.0
    monthly_income_usd_p50: float = 0.0
    monthly_income_usd_p90: float = 0.0
    income_consistency: float = 50.0
    income_volatility: float = 50.0
    growth_trend_pct: float = 0.0
    growth_score: float = 50.0
    engagement_score: float = 50.0
    bank_verified_monthly_income_inr: float | None = None
    monthly_obligations_inr: float | None = None
    bounce_count_6m: int | None = None
    avg_daily_balance_inr: float | None = None
    net_monthly_surplus_inr: float | None = None
    # Capital
    liquid_savings_inr: float | None = None
    net_worth_inr: float | None = None
    # Collateral
    is_secured: bool = False
    collateral_value_inr: float = 0.0
    has_guarantor: bool = False
    # Conditions
    platform_diversification: float = 50.0
    concentration_risk: float = 50.0
    platform_risk: float = 50.0
    loan_purpose: str | None = None
    requested_tenure_months: int | None = None
    # Identity / fraud
    identity_verified: bool = False
    fraud_flag_count: int = 0
    # Data sufficiency / labels
    data_confidence: float = 50.0
    data_points: int = 0
    creator_name: str | None = None
    niche: str | None = None

    requested_amount_inr: float | None = Field(
        default=None, description="Optional loan amount to assess against the limit."
    )


class CreditScoreResponse(BaseModel):
    model_version: str
    creator_name: str | None = None
    niche: str | None = None
    credit_score: int
    score_range: list[int]
    risk_band: str
    risk_band_label: str
    probability_of_default: float
    decision: str
    knockouts: list[str]
    income_forecast: dict[str, Any]
    affordability: dict[str, Any]
    recommended_limit_inr: int
    indicative_apr: float | None
    recommended_tenure_months: int
    loan_options: dict[str, Any] | None = None      # the loan at each allowed length
    assessment_basis: str | None = None
    provisional: bool | None = None
    currency: dict[str, Any]
    amount_assessment: dict[str, Any] | None
    five_c_scores: dict[str, Any]
    reason_codes: dict[str, Any]
    pillars: dict[str, Any]
    data_gaps: list[str]
    calibration: dict[str, Any]
