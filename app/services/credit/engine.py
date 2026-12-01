"""
Creator credit engine — built around the predicted income floor.

Pipeline (each step does ONE job, which is what makes it defensible):
    1. FORECAST   predict the sustainable monthly income floor (PSMI) from how
                  the channel is performing  -> income_forecast.predict_income_floor
    2. AFFORD     size the max loan from the SAFE floor (FOIR gate). This CAPS
                  the loan; it is not a score.
    3. RISK SCORE rank default likelihood (300-900). Income *size* is NOT scored
                  here (it's in steps 1-2); the score measures whether the floor
                  will HOLD (durability) and whether they'll PAY (character) and
                  whether they're already STRETCHED (strain).
    4. DECIDE     gates + band -> APPROVE / REFER / DECLINE, PD, price, limit.

Why this shape: a creator defaults mainly because their income is *fragile*
(falls over the loan term) — so the model leads with a forward income floor and
weights income durability highest. Income size alone never earns a good score;
a declining channel with great current earnings is still risky.

No LLM in the scoring path — pure arithmetic, reproducible, auditable (every
pillar, weight and contribution returned).

CALIBRATION (`calibration` in every response): weights, PD curve, FOIR caps and
the PSMI adjustment factors are an expert prior, not fitted on real repayments.
They are structured to be re-fit on a lender's own loan book; only the constants
below change. Graceful degradation: a missing data source goes neutral, lowers
confidence and tightens the limit rather than breaking.
"""

from __future__ import annotations

import math
from typing import Any

from app.services.credit.features import CreditFeatures
from app.services.credit.income_forecast import predict_income_floor

MODEL_VERSION = "creditscore-v0.3.1-floor"

INR_PER_USD = 83.0

# ── Risk-score pillar weights (sum to 1.0). Income DURABILITY dominates — for a
#    creator, whether future income holds predicts default better than anything.
_WEIGHTS: dict[str, float] = {
    # Character (0.26) — will they pay if they can?
    "bureau_history":         0.14,
    "reputation":             0.06,
    "track_record":           0.06,
    # Income durability (0.42) — will the predicted floor HOLD? (the moat)
    "trajectory":             0.12,
    "engagement_loyalty":     0.12,
    "income_consistency":     0.09,
    "concentration_platform": 0.09,
    # Current strain (0.22) — are they already stretched?
    "foir_level":             0.14,
    "cash_flow_conduct":      0.08,
    # Buffer (0.10)
    "capital_buffer":         0.06,
    "collateral":             0.04,
}
assert abs(sum(_WEIGHTS.values()) - 1.0) < 1e-9, "pillar weights must sum to 1.0"

# 5-C bucket for each pillar (NBFC-familiar rollup).
_PILLAR_C = {
    "bureau_history": "Character", "reputation": "Character", "track_record": "Character",
    "cash_flow_conduct": "Character",
    "trajectory": "Capacity", "engagement_loyalty": "Capacity",
    "income_consistency": "Capacity", "foir_level": "Capacity",
    "capital_buffer": "Capital", "collateral": "Collateral",
    "concentration_platform": "Conditions",
}

_SCORE_MIN, _SCORE_MAX = 300, 900
_PD_AT_MAX, _PD_AT_MIN = 0.015, 0.45

_BAND_LIMIT_MULTIPLE = {"A": 4.0, "B": 3.0, "C": 2.0, "D": 1.0, "E": 0.0}   # × PSMI
_BAND_APR = {"A": 0.18, "B": 0.22, "C": 0.26, "D": 0.32, "E": 0.36}
_BAND_TENURE_MONTHS = {"A": 12, "B": 12, "C": 9, "D": 6, "E": 0}

_MAX_FOIR = 0.50                  # existing obligations + new EMI ≤ 50% of SAFE floor
_MAX_EMI_SHARE = 0.30            # new EMI alone ≤ 30% of SAFE floor
_ABSOLUTE_LIMIT_CEILING_INR = 1_000_000
_LIMIT_ROUND_TO_INR = 1_000

_MIN_TENURE_MONTHS = 3           # shortest loan offered
_MAX_TENURE_MONTHS = 24          # longest a lender may choose; the band sets the RECOMMENDED length

_MIN_PSMI_INR = 8_000            # a floor this low can't service any meaningful loan
_THIN_FILE_CONFIDENCE = 45.0


def _clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, x))


def _lerp_score(value: float, in_lo: float, in_hi: float) -> float:
    if in_hi == in_lo:
        return 50.0
    return _clamp((value - in_lo) / (in_hi - in_lo) * 100.0)


def _typical_income_inr(f: CreditFeatures) -> float:
    if f.bank_verified_monthly_income_inr:
        return f.bank_verified_monthly_income_inr
    return max(0.0, f.monthly_income_usd_p50) * INR_PER_USD


def _current_foir(f: CreditFeatures) -> tuple[float | None, float]:
    income = _typical_income_inr(f)
    if f.monthly_obligations_inr is None or income <= 0:
        return None, income
    return f.monthly_obligations_inr / income, income


# ── Risk-score pillars (ranking only — NOT income size) ──────────────────────

def _p_bureau_history(f: CreditFeatures) -> tuple[float, dict]:
    if f.bureau_score is None:
        # Data UNAVAILABLE is neutral, never a penalty — absence of a bureau file
        # is not evidence of bad credit. It lowers confidence and tightens the
        # limit elsewhere; it must not dock the score.
        base, known = 50.0, False
    else:
        base, known = _lerp_score(f.bureau_score, 300, 900), True
    base -= f.bureau_defaults * 25.0
    base -= max(0, f.bureau_enquiries_6m - 3) * 5.0
    return _clamp(base), {"bureau_score": f.bureau_score, "bureau_known": known,
                          "defaults": f.bureau_defaults, "enquiries_6m": f.bureau_enquiries_6m}


def _p_reputation(f: CreditFeatures) -> tuple[float, dict]:
    return _clamp(100.0 - f.controversy_count * 35.0 - f.risk_flag_count * 12.0), \
        {"controversy_count": f.controversy_count, "risk_flag_count": f.risk_flag_count}


def _p_track_record(f: CreditFeatures) -> tuple[float, dict]:
    if f.tenure_months is None:
        tenure_score, known = 50.0, False   # unknown tenure is neutral, not a penalty
    else:
        tenure_score, known = _lerp_score(f.tenure_months, 0, 48), True
    audience = _lerp_score(math.log10(f.audience_size + 1), 3.0, 6.5) if f.audience_size > 0 else 0.0
    return 0.75 * tenure_score + 0.25 * audience, \
        {"tenure_months": f.tenure_months, "tenure_known": known, "audience_size": f.audience_size}


def _p_trajectory(f: CreditFeatures) -> tuple[float, dict]:
    trend = _lerp_score(f.growth_trend_pct, -50.0, 50.0)
    return 0.6 * _clamp(f.growth_score) + 0.4 * trend, \
        {"growth_score": round(_clamp(f.growth_score), 1), "growth_trend_pct": round(f.growth_trend_pct, 1)}


def _p_engagement_loyalty(f: CreditFeatures) -> tuple[float, dict]:
    return _clamp(f.engagement_score), {"engagement_score": round(_clamp(f.engagement_score), 1)}


def _p_income_consistency(f: CreditFeatures) -> tuple[float, dict]:
    consistency = _clamp(f.income_consistency)
    inv_vol = _clamp(100.0 - f.income_volatility)
    return 0.6 * consistency + 0.4 * inv_vol, \
        {"consistency": round(consistency, 1), "inverse_volatility": round(inv_vol, 1)}


def _p_concentration_platform(f: CreditFeatures) -> tuple[float, dict]:
    diversification = _clamp(f.platform_diversification)
    inv_conc = _clamp(100.0 - f.concentration_risk)
    inv_plat = _clamp(100.0 - f.platform_risk)
    return 0.4 * diversification + 0.3 * inv_conc + 0.3 * inv_plat, \
        {"platform_diversification": round(diversification, 1),
         "inverse_concentration_risk": round(inv_conc, 1), "inverse_platform_risk": round(inv_plat, 1)}


def _p_foir_level(f: CreditFeatures) -> tuple[float, dict]:
    foir, _ = _current_foir(f)
    if foir is None:
        return 55.0, {"foir": None, "obligations_known": False}
    return _lerp_score(_MAX_FOIR - foir, 0.0, _MAX_FOIR), \
        {"foir": round(foir, 3), "obligations_known": True, "monthly_obligations_inr": f.monthly_obligations_inr}


def _p_cash_flow_conduct(f: CreditFeatures) -> tuple[float, dict]:
    if f.bounce_count_6m is None:
        return 50.0, {"bank_data": False}
    return _clamp(100.0 - f.bounce_count_6m * 20.0), {"bank_data": True, "bounce_count_6m": f.bounce_count_6m}


def _p_capital_buffer(f: CreditFeatures) -> tuple[float, dict]:
    income = _typical_income_inr(f)
    if f.liquid_savings_inr is None and f.net_worth_inr is None:
        return 50.0, {"capital_data": False}   # no capital data is neutral, not a penalty
    score = 0.0
    if f.liquid_savings_inr is not None and income > 0:
        score = max(score, _lerp_score(f.liquid_savings_inr / income, 0, 6))
    if f.net_worth_inr is not None and income > 0:
        score = max(score, _lerp_score(f.net_worth_inr / income, 0, 24))
    return _clamp(score), {"capital_data": True, "liquid_savings_inr": f.liquid_savings_inr,
                           "net_worth_inr": f.net_worth_inr}


def _p_collateral(f: CreditFeatures) -> tuple[float, dict]:
    if f.is_secured and f.collateral_value_inr > 0:
        return 90.0, {"secured": True, "collateral_value_inr": f.collateral_value_inr}
    if f.has_guarantor:
        return 65.0, {"secured": False, "guarantor": True}
    return 30.0, {"secured": False, "guarantor": False}


_PILLAR_LABELS = {
    "bureau_history":         ("BUREAU", "Credit bureau history"),
    "reputation":             ("REPUTATION", "Brand-safety / controversy exposure"),
    "track_record":           ("TRACK_RECORD", "Operating history and audience base"),
    "trajectory":             ("TRAJECTORY", "Earnings growth trajectory"),
    "engagement_loyalty":     ("ENGAGEMENT", "Audience engagement / loyalty"),
    "income_consistency":     ("INCOME_CONSISTENCY", "Income steadiness"),
    "concentration_platform": ("CONCENTRATION", "Income concentration / platform dependency"),
    "foir_level":             ("FOIR", "Existing-obligation load (FOIR)"),
    "cash_flow_conduct":      ("CASH_CONDUCT", "Bank conduct (bounces)"),
    "capital_buffer":         ("CAPITAL", "Savings / net-worth buffer"),
    "collateral":             ("COLLATERAL", "Security / guarantor coverage"),
}


def _band(score: int) -> tuple[str, str]:
    if score >= 800: return "A", "Prime"
    if score >= 740: return "B", "Near-prime"
    if score >= 670: return "C", "Acceptable"
    if score >= 580: return "D", "Subprime"
    return "E", "High risk"


def _pd_from_score(score: int) -> float:
    frac = max(0.0, min(1.0, (_SCORE_MAX - score) / (_SCORE_MAX - _SCORE_MIN)))
    return round(_PD_AT_MAX * (_PD_AT_MIN / _PD_AT_MAX) ** frac, 4)


def _affordability(f: CreditFeatures, psmi_inr: float, tenure_months: int, apr: float) -> dict:
    """Size the max loan from the SAFE floor (PSMI), not from a lucky month.

    The affordable principal is the present value of the max serviceable EMI on a
    standard reducing-balance loan at the indicative APR — not EMI x months, which
    overstates the principal by ignoring interest.
    """
    obligations = f.monthly_obligations_inr or 0.0
    # new EMI must fit under FOIR on the floor, and under the EMI-share cap
    emi_from_foir = _MAX_FOIR * psmi_inr - obligations
    max_emi = min(_MAX_EMI_SHARE * psmi_inr, emi_from_foir)
    max_emi = max(0.0, max_emi)
    n = max(1, tenure_months)
    r = apr / 12.0
    if r > 0:
        affordable_principal = max_emi * (1.0 - (1.0 + r) ** (-n)) / r
    else:
        affordable_principal = max_emi * n
    return {"psmi_inr": round(psmi_inr, 2), "existing_obligations_inr": round(obligations, 2),
            "max_emi_inr": round(max_emi, 2), "affordable_principal_inr": round(affordable_principal, 2),
            "basis": "reducing_balance", "apr_used": apr}


def _recommended_limit_inr(band: str, psmi_inr: float, afford: dict, floor_confidence: float) -> int:
    if band == "E" or psmi_inr <= 0:
        return 0
    multiple_limit = psmi_inr * _BAND_LIMIT_MULTIPLE[band]
    confidence_factor = 0.5 + 0.5 * _clamp(floor_confidence) / 100.0
    limit = min(multiple_limit, afford["affordable_principal_inr"]) * confidence_factor
    limit = min(limit, _ABSOLUTE_LIMIT_CEILING_INR)
    return int(round(limit / _LIMIT_ROUND_TO_INR) * _LIMIT_ROUND_TO_INR)


def _emi(principal: float, apr: float, months: int) -> float:
    """Monthly instalment on a standard reducing-balance loan."""
    if principal <= 0 or months <= 0:
        return 0.0
    r = apr / 12.0
    return principal * r / (1.0 - (1.0 + r) ** (-months)) if r > 0 else principal / months


def _loan_options(band: str, f: CreditFeatures, psmi_inr: float, floor_confidence: float) -> dict | None:
    """The same loan sized at every length a lender may choose, shortest to longest.

    Up to the band's recommended length: a shorter loan means a bigger instalment,
    and the instalment must still fit inside the safe floor — so the most we'd
    lend can be lower at short lengths.

    Beyond the recommended length (a weaker band gets a shorter recommendation,
    because income is harder to predict further out) the lender may still stretch
    the loan, but the amount never rises above the recommended-length limit: a
    longer loan only makes each instalment smaller, at the cost of more interest.
    Those options are marked `beyond_recommended`.
    """
    recommended = _BAND_TENURE_MONTHS[band]
    if recommended < _MIN_TENURE_MONTHS:
        return None
    apr = _BAND_APR[band]

    def limit_at(months: int) -> int:
        afford = _affordability(f, psmi_inr, months, apr)
        return _recommended_limit_inr(band, psmi_inr, afford, floor_confidence)

    recommended_limit = limit_at(recommended)
    options = []
    for months in range(_MIN_TENURE_MONTHS, max(recommended, _MAX_TENURE_MONTHS) + 1):
        beyond = months > recommended
        limit = min(limit_at(months), recommended_limit) if beyond else limit_at(months)
        emi = _emi(limit, apr, months)
        options.append({
            "tenure_months": months,
            "limit_inr": limit,
            "emi_inr": round(emi),
            "total_repayment_inr": round(emi * months),
            "interest_inr": round(emi * months - limit),
            "emi_share_of_floor_pct": round(emi / psmi_inr * 100.0, 1) if psmi_inr > 0 else None,
            "beyond_recommended": beyond,
        })
    # What a lender needs to size their OWN loan from the floor: pick the share of
    # the floor that goes to repayment each month and the length; the amount is
    # the present value of those instalments. The engine's recommendation is one
    # point in that space; the hard ceiling on the share is the FOIR cap (existing
    # obligations + the new instalment may not exceed half the floor).
    obligations = f.monthly_obligations_inr or 0.0
    foir_room = max(0.0, _MAX_FOIR * psmi_inr - obligations)
    recommended_emi = _emi(recommended_limit, apr, recommended)
    return {"apr": apr, "recommended_tenure_months": recommended,
            "min_tenure_months": _MIN_TENURE_MONTHS,
            "max_tenure_months": options[-1]["tenure_months"],
            "max_emi_inr": _affordability(f, psmi_inr, recommended, apr)["max_emi_inr"],
            "floor_inr": round(psmi_inr, 2),
            "existing_obligations_inr": round(obligations, 2),
            "recommended_limit_inr": recommended_limit,
            "recommended_emi_inr": round(recommended_emi),
            "recommended_emi_share_pct": round(recommended_emi / psmi_inr * 100.0, 1) if psmi_inr > 0 else 0.0,
            "policy_emi_share_pct": round(_MAX_EMI_SHARE * 100.0, 1),       # share the engine itself won't go past
            "max_emi_share_pct": round(foir_room / psmi_inr * 100.0, 1) if psmi_inr > 0 else 0.0,
            "ceiling_inr": _ABSOLUTE_LIMIT_CEILING_INR,
            "options": options}


def _reason_codes(contributions: list[dict]) -> dict[str, list[dict]]:
    adverse = sorted((c for c in contributions if c["centered_contribution"] < 0),
                     key=lambda c: c["centered_contribution"])
    strengths = sorted((c for c in contributions if c["centered_contribution"] > 0),
                       key=lambda c: c["centered_contribution"], reverse=True)

    def fmt(c: dict, kind: str) -> dict:
        code, label = _PILLAR_LABELS[c["pillar"]]
        return {"code": f"{kind}_{code}", "pillar": c["pillar"], "credit_c": _PILLAR_C[c["pillar"]],
                "factor": label, "pillar_score": c["pillar_score"], "impact_points": c["centered_contribution"]}

    return {"adverse_action": [fmt(c, "ADV") for c in adverse[:5]],
            "strengths": [fmt(c, "POS") for c in strengths[:4]]}


def score_creditworthiness(
    features: CreditFeatures,
    requested_amount_inr: float | None = None,
) -> dict[str, Any]:
    f = features

    # ── 1. Forecast the income floor ─────────────────────────────────────────
    forecast = predict_income_floor(f, INR_PER_USD)
    psmi = forecast["psmi_inr"]
    floor_confidence = forecast["floor_confidence_pct"]

    # ── 2. Risk-score pillars (ranking only) ─────────────────────────────────
    pillar_funcs = {
        "bureau_history":         _p_bureau_history(f),
        "reputation":             _p_reputation(f),
        "track_record":           _p_track_record(f),
        "trajectory":             _p_trajectory(f),
        "engagement_loyalty":     _p_engagement_loyalty(f),
        "income_consistency":     _p_income_consistency(f),
        "concentration_platform": _p_concentration_platform(f),
        "foir_level":             _p_foir_level(f),
        "cash_flow_conduct":      _p_cash_flow_conduct(f),
        "capital_buffer":         _p_capital_buffer(f),
        "collateral":             _p_collateral(f),
    }
    pillar_detail: dict[str, Any] = {}
    contributions: list[dict] = []
    composite = 0.0
    for name, (pscore, detail) in pillar_funcs.items():
        weight = _WEIGHTS[name]
        composite += pscore * weight
        centered = round((pscore - 50.0) * weight * (_SCORE_MAX - _SCORE_MIN) / 100.0, 1)
        pillar_detail[name] = {"credit_c": _PILLAR_C[name], "score": round(pscore, 1),
                               "weight": weight, "weighted_points": round(pscore * weight, 2), "detail": detail}
        contributions.append({"pillar": name, "pillar_score": round(pscore, 1), "centered_contribution": centered})

    score = int(round(_SCORE_MIN + composite / 100.0 * (_SCORE_MAX - _SCORE_MIN)))
    score = max(_SCORE_MIN, min(_SCORE_MAX, score))
    band, band_label = _band(score)
    pd = _pd_from_score(score)

    # ── 3. Affordability from the floor ──────────────────────────────────────
    tenure = _BAND_TENURE_MONTHS[band] or 6
    afford = _affordability(f, psmi, tenure, _BAND_APR[band])

    # ── 4. Gates & knockouts ─────────────────────────────────────────────────
    knockouts: list[str] = []
    decline = refer = False

    if f.fraud_flag_count > 0:
        knockouts.append("FRAUD_FLAG"); decline = True
    if not f.identity_verified:
        knockouts.append("KYC_NOT_VERIFIED"); refer = True
    if f.bureau_defaults > 0 and (f.months_since_last_default is None or f.months_since_last_default < 12):
        knockouts.append("RECENT_BUREAU_DEFAULT"); decline = True
    if f.bureau_score is not None and f.bureau_score < 600:
        knockouts.append("BUREAU_SCORE_BELOW_FLOOR"); refer = True
    # A floor below the minimum is a reason to DECLINE only when the income is
    # verified. An unverified estimate that comes out low is not evidence of low
    # income — public data often can't see where a person earns (TV, films, brand
    # endorsements, a business). That is a gap to verify, with no loan sized yet.
    income_verified = f.bank_verified_monthly_income_inr is not None
    income_not_established = psmi < _MIN_PSMI_INR and not income_verified
    if psmi < _MIN_PSMI_INR:
        if income_verified:
            knockouts.append("INCOME_FLOOR_TOO_LOW"); decline = True
        else:
            knockouts.append("INCOME_NOT_ESTABLISHED"); refer = True
    if afford["max_emi_inr"] <= 0 and not income_not_established:
        knockouts.append("CANNOT_AFFORD_FROM_SAFE_FLOOR"); decline = True
    foir, _inc = _current_foir(f)
    if foir is not None and foir >= _MAX_FOIR:
        knockouts.append("FOIR_ABOVE_LIMIT"); decline = True
    # 2+ severe, independent controversy hits -> decline; a single web mention
    # may be a false positive (e.g. content ABOUT a scandal), so it only refers.
    if f.controversy_count >= 2 and band in ("D", "E"):
        knockouts.append("ACTIVE_CONTROVERSY_ON_WEAK_FILE"); decline = True
    elif f.controversy_count >= 1:
        knockouts.append("CONTROVERSY_NEEDS_REVIEW"); refer = True
    thin_file = f.data_confidence < _THIN_FILE_CONFIDENCE
    if thin_file:
        knockouts.append("THIN_FILE_LOW_CONFIDENCE"); refer = True

    if band == "E" or decline:
        decision = "DECLINE"
    elif band in ("C", "D") or refer:
        decision = "REFER"
    else:
        decision = "APPROVE"

    # ── 5. Limit / pricing ───────────────────────────────────────────────────
    if decision == "DECLINE" or income_not_established:
        limit_inr, apr, tenure_out = 0, None, 0     # no loan can be sized yet
        loan_options = None
    else:
        limit_inr = _recommended_limit_inr(band, psmi, afford, floor_confidence)
        apr, tenure_out = _BAND_APR[band], tenure
        loan_options = _loan_options(band, f, psmi, floor_confidence) if limit_inr > 0 else None

    amount_assessment = None
    if requested_amount_inr is not None:
        amount_assessment = {"requested_inr": round(requested_amount_inr, 2),
                             "approved_inr": min(requested_amount_inr, limit_inr),
                             "within_limit": requested_amount_inr <= limit_inr}

    # 5-C rollup
    c_rollup: dict[str, dict] = {}
    for name, pdct in pillar_detail.items():
        c = pdct["credit_c"]
        c_rollup.setdefault(c, {"weighted": 0.0, "weight": 0.0})
        c_rollup[c]["weighted"] += pdct["score"] * pdct["weight"]
        c_rollup[c]["weight"] += pdct["weight"]
    five_c_scores = {c: round(v["weighted"] / v["weight"], 1) for c, v in c_rollup.items()}

    # A pre-screen ranks the creator's PUBLIC profile on ESTIMATED income, not
    # verified financials — a provisional read, never a settled risk grade. The
    # driver is whether the money is VERIFIED (bank income via Account Aggregator,
    # bureau, or bank-conduct data), NOT identity_verified — the YouTube pre-screen
    # sets that True only to clear the KYC knockout, which used to keep this flag
    # permanently False for every public-data assessment.
    unverified_basis = (not income_verified
                        and f.bureau_score is None
                        and f.bounce_count_6m is None)

    return {
        "model_version": MODEL_VERSION,
        "assessment_basis": "public_unverified" if unverified_basis else "verified_inputs",
        "provisional": unverified_basis,
        "creator_name": f.creator_name,
        "niche": f.niche,
        "credit_score": score,
        "score_range": [_SCORE_MIN, _SCORE_MAX],
        "risk_band": band,
        "risk_band_label": band_label,
        "probability_of_default": pd,
        "decision": decision,
        "knockouts": knockouts,
        "income_forecast": forecast,                 # the predicted floor — the centerpiece
        "affordability": afford,
        "recommended_limit_inr": limit_inr,
        "indicative_apr": apr,
        "recommended_tenure_months": tenure_out,
        "loan_options": loan_options,                # the loan at each allowed length
        "currency": {"display": "INR", "inr_per_usd": INR_PER_USD},
        "amount_assessment": amount_assessment,
        "five_c_scores": five_c_scores,
        "reason_codes": _reason_codes(contributions),
        "pillars": pillar_detail,
        "data_gaps": [name for name, (_s, d) in pillar_funcs.items()
                      if d.get("bank_data") is False or d.get("capital_data") is False
                      or d.get("obligations_known") is False or d.get("bureau_known") is False],
        "calibration": {
            "status": "uncalibrated_prior",
            "note": ("Weights, PD curve, FOIR caps and the PSMI adjustment factors are an expert "
                     "prior, not fitted on real repayments. Recalibrate on the lender's own book."),
        },
    }
