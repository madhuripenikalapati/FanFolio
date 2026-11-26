"""
Deterministic tests for the floor-based credit model. No DB / network.

    python -m pytest tests/test_credit_engine.py -q
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.credit import CreditFeatures, score_creditworthiness, features_from_dict  # noqa: E402
from app.services.credit.engine import _WEIGHTS, _SCORE_MIN, _SCORE_MAX  # noqa: E402
from app.services.credit.income_forecast import predict_income_floor  # noqa: E402
from app.services.credit.bank_statement import analyze_statements  # noqa: E402
from app.services.credit import aa_samples  # noqa: E402


def _strong() -> CreditFeatures:
    return CreditFeatures(
        bureau_score=780, bureau_enquiries_6m=1, tenure_months=52, audience_size=1_200_000,
        monthly_income_usd_p10=3200, monthly_income_usd_p50=4000, monthly_income_usd_p90=5200,
        income_consistency=82, income_volatility=22, growth_trend_pct=14, growth_score=72, engagement_score=78,
        bank_verified_monthly_income_inr=330_000, monthly_obligations_inr=60_000,
        bounce_count_6m=0, avg_daily_balance_inr=250_000, net_monthly_surplus_inr=180_000,
        liquid_savings_inr=900_000, net_worth_inr=3_000_000, has_guarantor=True,
        platform_diversification=78, concentration_risk=28, platform_risk=25,
        identity_verified=True, data_confidence=90, data_points=160,
    )


def _weak() -> CreditFeatures:
    return CreditFeatures(
        bureau_score=640, bureau_enquiries_6m=6, controversy_count=2, risk_flag_count=3,
        tenure_months=30, audience_size=500_000,
        monthly_income_usd_p10=120, monthly_income_usd_p50=900, monthly_income_usd_p90=3000,
        income_consistency=28, income_volatility=80, growth_trend_pct=-35, growth_score=30, engagement_score=25,
        bank_verified_monthly_income_inr=75_000, monthly_obligations_inr=45_000,
        bounce_count_6m=4, avg_daily_balance_inr=8_000, net_monthly_surplus_inr=-5_000,
        platform_diversification=20, concentration_risk=85, platform_risk=78,
        identity_verified=True, data_confidence=66, data_points=95,
    )


def _declining_star() -> CreditFeatures:
    # Rich TODAY but falling fast — the case the floor model must handle well.
    return CreditFeatures(
        bureau_score=760, tenure_months=40, audience_size=2_000_000,
        monthly_income_usd_p10=3000, monthly_income_usd_p50=4500, monthly_income_usd_p90=7000,
        income_consistency=48, income_volatility=55, growth_trend_pct=-40, growth_score=28, engagement_score=30,
        bank_verified_monthly_income_inr=360_000, monthly_obligations_inr=50_000,
        bounce_count_6m=0, avg_daily_balance_inr=120_000, net_monthly_surplus_inr=60_000,
        platform_diversification=25, concentration_risk=80, platform_risk=75,
        identity_verified=True, data_confidence=85, data_points=140,
    )


# ── Structure ────────────────────────────────────────────────────────────────

def test_weights_sum_to_one():
    assert abs(sum(_WEIGHTS.values()) - 1.0) < 1e-9


def test_score_within_bounds():
    for f in (_strong(), _weak(), _declining_star(), CreditFeatures(identity_verified=True)):
        assert _SCORE_MIN <= score_creditworthiness(f)["credit_score"] <= _SCORE_MAX


def test_deterministic():
    f = _strong()
    assert score_creditworthiness(f) == score_creditworthiness(f)


def test_five_c_scores_present():
    r = score_creditworthiness(_strong())
    assert set(r["five_c_scores"]) == {"Character", "Capacity", "Capital", "Collateral", "Conditions"}


# ── The income floor (the heart) ─────────────────────────────────────────────

def test_floor_never_above_typical():
    for f in (_strong(), _weak(), _declining_star()):
        fc = predict_income_floor(f, 83.0)
        assert fc["psmi_inr"] <= fc["typical_income_inr"] + 1e-6


def test_declining_creator_gets_cut_floor():
    # Same-ish current income, but declining -> floor must be well below typical.
    fc = predict_income_floor(_declining_star(), 83.0)
    assert fc["psmi_inr"] < 0.8 * fc["typical_income_inr"]
    assert fc["direction"] == "declining"


def test_growing_floor_higher_than_declining_for_same_income():
    growing = _declining_star()
    growing.growth_trend_pct = 25
    growing.growth_score = 72
    growing.engagement_score = 78
    growing.income_consistency = 80
    up = predict_income_floor(growing, 83.0)["psmi_inr"]
    down = predict_income_floor(_declining_star(), 83.0)["psmi_inr"]
    assert up > down


def test_declining_star_limited_despite_high_income():
    # Rich today but the floor is cut, so the limit stays modest vs a grower.
    decl = score_creditworthiness(_declining_star())
    grow = score_creditworthiness(_strong())
    assert decl["recommended_limit_inr"] < grow["recommended_limit_inr"]


def test_loan_sized_from_floor_not_typical():
    r = score_creditworthiness(_declining_star())
    # affordable principal is derived from PSMI, not the (higher) typical income
    assert r["affordability"]["psmi_inr"] == r["income_forecast"]["psmi_inr"]


# ── Decisions & gates ────────────────────────────────────────────────────────

def test_strong_approves_weak_declines():
    assert score_creditworthiness(_strong())["decision"] == "APPROVE"
    assert score_creditworthiness(_weak())["decision"] == "DECLINE"


def test_strong_beats_weak_and_pd_monotonic():
    s, w = score_creditworthiness(_strong()), score_creditworthiness(_weak())
    assert s["credit_score"] > w["credit_score"]
    assert s["probability_of_default"] < w["probability_of_default"]


def test_no_kyc_cannot_auto_approve():
    f = _strong(); f.identity_verified = False
    assert "KYC_NOT_VERIFIED" in score_creditworthiness(f)["knockouts"]
    assert score_creditworthiness(f)["decision"] != "APPROVE"


def test_fraud_flag_declines():
    f = _strong(); f.fraud_flag_count = 1
    assert score_creditworthiness(f)["decision"] == "DECLINE"


def test_recent_default_declines():
    f = _strong(); f.bureau_defaults = 1; f.months_since_last_default = 3
    assert "RECENT_BUREAU_DEFAULT" in score_creditworthiness(f)["knockouts"]


def test_foir_breach_declines():
    f = _strong(); f.bank_verified_monthly_income_inr = 100_000; f.monthly_obligations_inr = 55_000
    r = score_creditworthiness(f)
    assert "FOIR_ABOVE_LIMIT" in r["knockouts"] and r["decision"] == "DECLINE"


def test_income_floor_too_low_declines():
    f = CreditFeatures(identity_verified=True, bureau_score=720, data_confidence=70,
                       monthly_income_usd_p10=50, monthly_income_usd_p50=80)  # ~₹6.6k floor
    r = score_creditworthiness(f)
    assert "INCOME_FLOOR_TOO_LOW" in r["knockouts"] and r["decision"] == "DECLINE"


def test_thin_file_refers():
    f = _strong(); f.data_confidence = 30
    assert score_creditworthiness(f)["decision"] in ("REFER", "DECLINE")


# ── Graceful degradation & AA ────────────────────────────────────────────────

def test_data_gaps_reported():
    f = CreditFeatures(identity_verified=True, bureau_score=None, data_confidence=55,
                       monthly_income_usd_p50=700, monthly_income_usd_p10=300)
    gaps = score_creditworthiness(f)["data_gaps"]
    assert "bureau_history" in gaps and "cash_flow_conduct" in gaps and "capital_buffer" in gaps


def test_aa_prime_derives_strong_income_and_no_bounces():
    a = analyze_statements(aa_samples.generate_transactions("prime"))
    assert a["months_covered"] == 6 and a["bounce_count"] == 0
    assert a["verified_monthly_income_inr"] > 250_000


def test_aa_patch_fills_cash_conduct_gap():
    a = analyze_statements(aa_samples.generate_transactions("prime"))
    f = features_from_dict({"identity_verified": True, "bureau_score": 760,
                            "growth_trend_pct": 10, "growth_score": 70, "engagement_score": 70,
                            **a["feature_patch"]})
    r = score_creditworthiness(f, requested_amount_inr=200_000)
    assert "cash_flow_conduct" not in r["data_gaps"]
    assert r["decision"] in ("APPROVE", "REFER", "DECLINE")


def test_reason_codes_tagged_and_amount_assessed():
    r = score_creditworthiness(_weak(), requested_amount_inr=50_000)
    for rc in r["reason_codes"]["adverse_action"]:
        assert rc["code"].startswith("ADV_")
        assert rc["credit_c"] in {"Character", "Capacity", "Capital", "Collateral", "Conditions"}
    assert r["amount_assessment"]["approved_inr"] <= r["recommended_limit_inr"]
