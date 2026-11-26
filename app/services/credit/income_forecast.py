"""
Predicted Sustainable Monthly Income (PSMI) — the forward income floor.

This is the heart of the creator credit model. A loan is repaid over months, so
what matters is not today's income but the income the creator can *reliably*
earn over the loan term — and lenders care about the downside, not the best case.

PSMI answers: "even if things go a bit badly, what's the safe monthly income we
can lend against?" We start from a conservative current floor (bad-month income),
then adjust it by how the channel is actually performing:

  * trajectory  — are views/earnings growing or declining?  (forward direction)
  * engagement  — is the audience loyal? (loyal audience => stickier income)
  * consistency — has income historically been steady or erratic?

Growth lifts the floor modestly; decline and fragility cut it. The result is
deliberately conservative: PSMI is never set above a typical month. Income *size*
is handled here (and in affordability); the risk score does not re-score it.
"""

from __future__ import annotations

from typing import Any


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _trajectory_factor(growth_trend_pct: float, growth_score: float) -> float:
    """
    Combine direction (recent vs older velocity) and momentum (0-100) into a
    multiplier in [0.70, 1.15]. Declining channels get a haircut; strong, high-
    momentum growth gets a capped lift (we don't over-reward hype).
    """
    direction = _clamp((growth_trend_pct + 30.0) / 60.0)   # -30% -> 0, +30% -> 1
    momentum = _clamp(growth_score / 100.0)
    blend = 0.6 * direction + 0.4 * momentum               # 0..1
    return 0.70 + blend * 0.45


def _engagement_factor(engagement_score: float) -> float:
    """Loyal, engaged audience protects the floor. [0.85, 1.10]."""
    return 0.85 + _clamp(engagement_score / 100.0) * 0.25


def _consistency_factor(income_consistency: float) -> float:
    """Historically steady income is more dependable. [0.90, 1.10]."""
    return 0.90 + _clamp(income_consistency / 100.0) * 0.20


def predict_income_floor(f: Any, inr_per_usd: float) -> dict[str, Any]:
    """
    Forecast the sustainable monthly income floor (INR) and a confidence in it.

    `f` is a CreditFeatures. Income comes in as USD p10/p50 (platform proxy or,
    when AA-linked, the verified figures converted to USD by the AA adapter);
    `bank_verified_monthly_income_inr` set => verified (smaller uncertainty).
    """
    verified = f.bank_verified_monthly_income_inr is not None
    floor_inr = max(0.0, f.monthly_income_usd_p10) * inr_per_usd       # bad-month income
    typical_inr = max(0.0, f.monthly_income_usd_p50) * inr_per_usd     # typical month

    # Unverified income is less certain -> start from a lower base.
    base_floor = floor_inr if verified else floor_inr * 0.85

    traj = _trajectory_factor(f.growth_trend_pct, f.growth_score)
    eng = _engagement_factor(f.engagement_score)
    cons = _consistency_factor(f.income_consistency)

    psmi = base_floor * traj * eng * cons
    # Stay conservative: never predict a floor above a typical month.
    if typical_inr > 0:
        psmi = min(psmi, typical_inr)
    psmi = max(0.0, psmi)

    # Confidence in the floor: data coverage + verification + income steadiness.
    confidence = 0.45 * _clamp(f.data_confidence / 100.0) \
        + (0.30 if verified else 0.0) \
        + 0.25 * _clamp(f.income_consistency / 100.0)
    confidence_pct = round(confidence * 100.0, 1)

    return {
        "psmi_inr": round(psmi, 2),                 # the floor we lend against
        "typical_income_inr": round(typical_inr, 2),
        "bad_month_income_inr": round(floor_inr, 2),
        "verified": verified,
        "floor_confidence_pct": confidence_pct,
        # "declining" is reserved for a real downtrend; a mild dip in view velocity
        # while the channel is otherwise healthy is "softening", not decline.
        "direction": "growing" if f.growth_trend_pct > 5
                     else "declining" if f.growth_trend_pct < -15
                     else "softening" if f.growth_trend_pct < -5 else "flat",
        "factors": {
            "trajectory": round(traj, 3),
            "engagement": round(eng, 3),
            "consistency": round(cons, 3),
        },
    }
