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


def test_verified_income_floor_too_low_declines():
    f = CreditFeatures(identity_verified=True, bureau_score=720, data_confidence=70,
                       monthly_income_usd_p10=50, monthly_income_usd_p50=80,   # ~₹6.6k floor
                       bank_verified_monthly_income_inr=6_600)
    r = score_creditworthiness(f)
    assert "INCOME_FLOOR_TOO_LOW" in r["knockouts"] and r["decision"] == "DECLINE"


def test_unverified_low_estimate_is_not_a_decline():
    """A low estimate from public data means we can't see the income, not that it's low."""
    f = CreditFeatures(identity_verified=True, data_confidence=60, engagement_score=80, growth_score=80,
                       monthly_income_usd_p10=45, monthly_income_usd_p50=195)   # a celebrity's YouTube-only estimate
    r = score_creditworthiness(f)
    assert r["decision"] == "REFER"
    assert "INCOME_NOT_ESTABLISHED" in r["knockouts"]
    assert "INCOME_FLOOR_TOO_LOW" not in r["knockouts"] and "CANNOT_AFFORD_FROM_SAFE_FLOOR" not in r["knockouts"]
    assert r["recommended_limit_inr"] == 0 and r["indicative_apr"] is None   # no loan sized yet


def test_unverified_zero_estimate_is_not_a_decline():
    r = score_creditworthiness(CreditFeatures(identity_verified=True, data_confidence=60))
    assert r["decision"] == "REFER" and "INCOME_NOT_ESTABLISHED" in r["knockouts"]


def test_fraud_still_declines_when_income_not_established():
    f = CreditFeatures(identity_verified=True, fraud_flag_count=1, monthly_income_usd_p10=45, monthly_income_usd_p50=195)
    assert score_creditworthiness(f)["decision"] == "DECLINE"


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


# ── platform payouts: real YouTube income from who paid it ───────────────────

def _credit(day: str, amount: float, narration: str, **extra) -> dict:
    return {"date": day, "amount": amount, "type": "CREDIT", "narration": narration,
            "balance": 100_000, **extra}


def test_youtube_payouts_identified_by_remitter():
    a = analyze_statements(aa_samples.generate_transactions("prime"))
    yt = a["platform_payouts"]["youtube"]
    assert yt["months_with_payout"] == 6 and yt["payout_count"] == 6
    assert 0 < yt["min_monthly_inr"] <= yt["median_monthly_inr"]
    assert 0 < yt["share_of_income_pct"] < 100
    assert sum(yt["monthly_series"].values()) == pytest_approx(yt["total_inr"])


def test_no_platform_payer_is_reported_not_penalised():
    with_yt = analyze_statements(aa_samples.generate_transactions("prime"))
    thin = analyze_statements(aa_samples.generate_transactions("thin"))
    assert thin["platform_payouts"] == {} and thin["estimate_check"] is None
    # detecting payouts adds information only — it never changes the features scored
    assert "platform_payouts" not in with_yt["feature_patch"]
    assert set(with_yt["feature_patch"]) == set(thin["feature_patch"])


def test_month_without_payout_counts_as_zero_floor():
    txns = [_credit("2026-06-22", 40_000, "INWARD REMITTANCE GOOGLE ASIA PACIFIC PTE LTD"),
            _credit("2026-07-05", 90_000, "Brand deal"),                      # no YouTube payout in July
            _credit("2026-08-22", 60_000, "x", counterparty="Google Asia Pacific Pte. Ltd.")]
    yt = analyze_statements(txns)["platform_payouts"]["youtube"]
    assert yt["months_covered"] == 3 and yt["months_with_payout"] == 2
    assert yt["min_monthly_inr"] == 0 and yt["median_monthly_inr"] == 40_000
    assert yt["share_of_income_pct"] == round(100_000 / 190_000 * 100, 1)
    assert yt["last_payout_date"] == "2026-08-22"


def test_other_google_credits_are_not_youtube_income():
    txns = [_credit("2026-06-10", 5_000, "UPI/GOOGLE PAY/refund from friend"),
            _credit("2026-06-12", 2_000, "GOOGLE INDIA DIGITAL cashback")]
    assert analyze_statements(txns)["platform_payouts"] == {}


def test_estimate_check_compares_verified_with_prescreen():
    txns = [_credit(f"2026-0{m}-22", 50_000, "INWARD REMITTANCE GOOGLE ASIA PACIFIC PTE LTD") for m in (6, 7, 8)]
    chk = analyze_statements(txns, estimated_adsense_monthly_inr=100_000)["estimate_check"]
    assert chk["verified_to_estimate_ratio"] == 0.5
    assert analyze_statements(txns)["estimate_check"] is None


def pytest_approx(x, tol=3):
    class _A:
        def __eq__(self, other): return abs(other - x) <= tol
    return _A()


# ── loan options: the same loan at every length the band allows ──────────────

def test_loan_options_cover_band_range_and_match_headline():
    r = score_creditworthiness(_strong())
    lo = r["loan_options"]
    months = [o["tenure_months"] for o in lo["options"]]
    assert months == list(range(3, 25)) and lo["max_tenure_months"] == 24
    rec = next(o for o in lo["options"] if o["tenure_months"] == r["recommended_tenure_months"])
    assert rec["limit_inr"] == r["recommended_limit_inr"] and lo["apr"] == r["indicative_apr"]
    assert rec["beyond_recommended"] is False


def test_longer_than_recommended_never_lends_more_only_lowers_instalment():
    for f in (_strong(), _declining_star()):
        r = score_creditworthiness(f)
        if not r["loan_options"]:
            continue
        opts = r["loan_options"]["options"]
        beyond = [o for o in opts if o["beyond_recommended"]]
        assert beyond and all(o["tenure_months"] > r["recommended_tenure_months"] for o in beyond)
        assert all(o["limit_inr"] <= r["recommended_limit_inr"] for o in beyond)
        emis = [o["emi_inr"] for o in beyond]
        assert emis == sorted(emis, reverse=True)                 # longer -> smaller instalment
        interest = [o["interest_inr"] for o in beyond]
        assert interest == sorted(interest)                       # ... and more interest


def test_loan_option_instalment_is_real_emi_and_fits_the_floor():
    r = score_creditworthiness(_strong())
    lo = r["loan_options"]
    for o in lo["options"]:
        n, p, rate = o["tenure_months"], o["limit_inr"], lo["apr"] / 12
        expected = p * rate / (1 - (1 + rate) ** -n)
        assert abs(o["emi_inr"] - expected) <= 1
        assert o["emi_inr"] <= lo["max_emi_inr"] + 0.01 * lo["max_emi_inr"] + 100   # limit rounds to ₹1,000
        assert abs(o["total_repayment_inr"] - o["emi_inr"] * n) <= n
        assert o["interest_inr"] >= 0


def test_shorter_loan_never_lends_more():
    opts = score_creditworthiness(_strong())["loan_options"]["options"]
    limits = [o["limit_inr"] for o in opts]
    assert limits == sorted(limits)


def test_no_loan_options_when_no_loan_is_sized():
    declined = score_creditworthiness(CreditFeatures(identity_verified=True, fraud_flag_count=1,
                                                     monthly_income_usd_p10=3000, monthly_income_usd_p50=4000))
    unsized = score_creditworthiness(CreditFeatures(identity_verified=True, data_confidence=60,
                                                    monthly_income_usd_p10=45, monthly_income_usd_p50=195))
    assert declined["loan_options"] is None and unsized["loan_options"] is None


def test_loan_terms_let_a_lender_size_their_own_loan():
    f = _strong()
    r = score_creditworthiness(f)
    lo = r["loan_options"]
    floor = r["income_forecast"]["psmi_inr"]
    assert lo["floor_inr"] == floor and lo["ceiling_inr"] == 1_000_000
    # the share ceiling is the FOIR cap: obligations + new instalment <= half the floor
    room = max(0.0, 0.5 * floor - (f.monthly_obligations_inr or 0))
    assert abs(lo["max_emi_share_pct"] - room / floor * 100) < 0.1
    assert lo["policy_emi_share_pct"] == 30.0
    # the recommendation is a point inside that space
    assert lo["recommended_limit_inr"] == r["recommended_limit_inr"]
    assert abs(lo["recommended_emi_share_pct"] - lo["recommended_emi_inr"] / floor * 100) < 0.1
    assert lo["recommended_emi_share_pct"] <= lo["max_emi_share_pct"] + 0.1


def test_no_obligations_known_gives_half_the_floor_as_ceiling():
    r = score_creditworthiness(CreditFeatures(identity_verified=True, data_confidence=70, growth_score=70,
                                              engagement_score=70, income_consistency=70,
                                              monthly_income_usd_p10=900, monthly_income_usd_p50=2000))
    assert r["loan_options"]["max_emi_share_pct"] == 50.0
