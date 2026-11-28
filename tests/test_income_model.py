"""
Deterministic tests for the bottom-up personal-income model. No DB / network.

    python -m pytest tests/test_income_model.py -q
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.credit import CreditFeatures, score_creditworthiness  # noqa: E402
from app.services.credit.income_model import (  # noqa: E402
    INR_PER_USD, _india_annual_tax, estimate_personal_income,
)

NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)


def _video(days_ago: float, views: int, seconds: int, v30: int | None = None) -> dict:
    return {
        "published_at": (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duration": f"PT{seconds // 60}M{seconds % 60}S",
        "view_count": views,
        "velocity_30d_est": v30 if v30 is not None else (views if seconds > 60 else None),
        "is_short": seconds <= 60,
    }


def _channel_data(videos: list[dict], country: str = "IN", subs: int = 200_000,
                  name: str = "Some Creator", keywords: str = "") -> dict:
    return {"channel": {"name": name, "country": country, "subscriber_count": subs, "keywords": keywords},
            "metrics": {}, "recent_videos": videos}


def _weekly_longform(n: int = 10, views: int = 50_000, spread: float = 0.3) -> list[dict]:
    """n long-form videos one week apart, views alternating around `views`."""
    out = []
    for i in range(n):
        v = int(views * (1 + spread * (1 if i % 2 else -1)))
        out.append(_video(7 * i + 10, v, 12 * 60))
    return out


def _brands(freq: str = "none") -> dict:
    return {"available": True, "deal_frequency": freq, "brands": []}


# ── reconciliation: every rupee traces back to its inputs ────────────────────

def test_adsense_reconciles_with_views_and_rpm():
    inc = estimate_personal_income(_channel_data(_weekly_longform()), "tech", _brands(), now=NOW)
    ad = inc["streams"]["adsense"]
    expected = (ad["monthly_longform_views"] / 1000 * ad["rpm_usd"]
                + ad["monthly_shorts_views"] / 1000 * ad["shorts_rpm_usd"]) * ad["fx_inr_per_usd"]
    assert ad["base_inr"] == pytest.approx(expected, rel=1e-3, abs=2)


def test_take_home_is_gross_minus_costs_minus_tax():
    inc = estimate_personal_income(_channel_data(_weekly_longform(views=400_000)), "tech",
                                   _brands("occasional"), now=NOW)
    s = inc["streams"]
    gross = s["adsense"]["base_inr"] + s["sponsorship"]["base_inr"] + s["affiliate"]["base_inr"]
    assert inc["gross_business_inr"] == pytest.approx(gross, abs=3)
    take_home = gross - inc["operating_cost"]["monthly_opex_inr"] - inc["tax"]["monthly_inr"]["base"]
    assert inc["scenarios"]["base_inr"] == pytest.approx(take_home, abs=3)


def test_scenarios_are_ordered():
    inc = estimate_personal_income(_channel_data(_weekly_longform()), "education", _brands("frequent"), now=NOW)
    sc = inc["scenarios"]
    assert sc["conservative_inr"] <= sc["base_inr"] <= sc["strong_inr"]
    assert (inc["low_inr"], inc["mid_inr"], inc["high_inr"]) == \
        (sc["conservative_inr"], sc["base_inr"], sc["strong_inr"])


# ── the bugs this model was fixed for ────────────────────────────────────────

def test_creator_own_pay_is_not_a_cost():
    """A solo creator grossing well under ₹1.3L/month must not be zeroed out."""
    inc = estimate_personal_income(_channel_data(_weekly_longform(n=8, views=60_000), subs=50_000),
                                   "education", _brands(), now=NOW)
    assert inc["gross_business_inr"] < 130_000
    assert inc["scenarios"]["base_inr"] > 0
    assert inc["operating_cost"]["creator_pay_is_a_cost"] is False


def test_costs_never_exceed_cap_share_of_gross():
    # many cheap videos: production cost alone would exceed gross
    vids = [_video(i + 8, 2_000, 10 * 60) for i in range(40)]
    inc = estimate_personal_income(_channel_data(vids, subs=5_000), "general", _brands(), now=NOW)
    assert inc["operating_cost"]["monthly_opex_inr"] <= 0.60 * inc["gross_business_inr"] + 1
    assert inc["scenarios"]["base_inr"] > 0


def test_three_minute_videos_are_priced_as_shorts():
    vids = [_video(i + 8, 300_000, 150) for i in range(20)]          # 2.5-minute verticals
    inc = estimate_personal_income(_channel_data(vids), "tech", _brands(), now=NOW)
    assert inc["inputs"]["shorts_in_window"] == 20
    assert inc["inputs"]["longform_videos_in_window"] == 0
    assert inc["streams"]["adsense"]["monthly_longform_views"] == 0


def test_integrations_capped_by_longform_output():
    # one long-form video a month, "frequent" sponsor reads -> at most 1 integration
    vids = [_video(10, 100_000, 15 * 60), _video(40, 100_000, 15 * 60)]
    inc = estimate_personal_income(_channel_data(vids), "tech", _brands("frequent"), now=NOW)
    assert inc["streams"]["sponsorship"]["integrations_per_month"] <= inc["inputs"]["longform_per_month"] + 1e-9


def test_upload_rate_not_biased_by_whole_day_rounding():
    # 30 long-form videos, one every 0.9 days (whole-day gaps would read 0 and inflate the rate)
    vids = [_video(8 + 0.9 * i, 50_000, 12 * 60) for i in range(30)]
    inc = estimate_personal_income(_channel_data(vids), "tech", _brands(), now=NOW)
    assert inc["inputs"]["longform_per_month"] == pytest.approx(30 / (8 + 0.9 * 29) * 30, rel=0.01)


def test_bad_month_narrows_with_posting_volume():
    """Per-video p15 for every video at once is a joint tail, not a bad month."""
    views = [30_000 + 2_000 * (i * 7 % 20) for i in range(20)]           # spread 30k..68k
    weekly = [_video(8 + 7 * i, v, 12 * 60) for i, v in enumerate(views)]
    daily = [_video(8 + 1 * i, v, 12 * 60) for i, v in enumerate(views)]
    few = estimate_personal_income(_channel_data(weekly), "tech", _brands(), now=NOW)
    many = estimate_personal_income(_channel_data(daily), "tech", _brands(), now=NOW)
    def ratio(inc):
        a = inc["inputs"]["longform_avg_video_by_month"]
        return a["bad"] / a["typical"]
    assert ratio(many) > ratio(few)


def test_no_sponsor_data_is_unquantified_not_zero_valued_silently():
    inc = estimate_personal_income(_channel_data(_weekly_longform()), "tech", {"available": False}, now=NOW)
    assert inc["streams"]["sponsorship"]["base_inr"] == 0
    assert any("sponsor detection unavailable" in s for s in inc["unquantified_streams"])


def test_regional_language_lowers_rpm():
    base = estimate_personal_income(_channel_data(_weekly_longform()), "tech", _brands(), now=NOW)
    telugu = estimate_personal_income(_channel_data(_weekly_longform(), name="Tech in Telugu"),
                                      "tech", _brands(), now=NOW)
    assert telugu["streams"]["adsense"]["rpm_usd"] < base["streams"]["adsense"]["rpm_usd"]


# ── tax ──────────────────────────────────────────────────────────────────────

def test_india_tax_nil_up_to_12_lakh():
    assert _india_annual_tax(1_200_000) == 0


def test_india_tax_15_lakh():
    # 4-8L @5% = 20k, 8-12L @10% = 40k, 12-15L @15% = 45k -> 105k, +4% cess
    assert _india_annual_tax(1_500_000) == pytest.approx(105_000 * 1.04)


def test_india_tax_marginal_relief_just_above_rebate():
    # at ₹12.1L, tax can't exceed the ₹10k earned above the ₹12L rebate limit
    assert _india_annual_tax(1_210_000) == pytest.approx(10_000 * 1.04)


# ── end to end into the engine ───────────────────────────────────────────────

def test_modest_healthy_creator_not_knocked_out_on_income():
    inc = estimate_personal_income(_channel_data(_weekly_longform(n=10, views=80_000), subs=150_000),
                                   "education", _brands("occasional"), now=NOW)
    f = CreditFeatures(
        creator_name="Modest", monthly_income_usd_p10=inc["low_inr"] / INR_PER_USD,
        monthly_income_usd_p50=inc["mid_inr"] / INR_PER_USD,
        monthly_income_usd_p90=inc["high_inr"] / INR_PER_USD,
        growth_trend_pct=5, growth_score=60, engagement_score=60, income_consistency=60,
        income_volatility=40, identity_verified=True, data_confidence=60,
    )
    out = score_creditworthiness(f)
    assert "INCOME_FLOOR_TOO_LOW" not in out["knockouts"] and "INCOME_NOT_ESTABLISHED" not in out["knockouts"]
    assert out["income_forecast"]["psmi_inr"] > 0


# ── evidence weighting: thin samples can't carry the floor ───────────────────

def test_thin_longform_evidence_cuts_conservative_not_base():
    thin = [_video(10, 1_000_000, 40 * 60)] + [_video(8 + i * 0.3, 300_000, 45) for i in range(20)]
    inc = estimate_personal_income(_channel_data(thin), "education", _brands("frequent"), now=NOW)
    ev = inc["evidence"]
    assert ev["longform_weight"] == pytest.approx(1 / 8)
    assert ev["shorts_weight"] == 1.0
    assert inc["scenarios"]["conservative_inr"] < ev["conservative_before_weighting_inr"]
    assert inc["coverage"] == "partial"
    assert 1 / 8 < ev["evidence_factor"] < 1.0
    assert inc["scenarios"]["conservative_inr"] == pytest.approx(
        ev["conservative_before_weighting_inr"] * ev["evidence_factor"], rel=1e-3)
    # base estimate is untouched by the evidence factor
    assert inc["scenarios"]["base_inr"] > ev["conservative_before_weighting_inr"]


def test_partial_evidence_is_proportional_not_magnified_by_fixed_costs():
    """5 of 8 long-form videos must not wipe out the floor via operating leverage."""
    vids = [_video(10 + 12 * i, 150_000, 20 * 60) for i in range(5)] + \
           [_video(8 + i, 100_000, 50) for i in range(40)]
    inc = estimate_personal_income(_channel_data(vids, subs=1_200_000), "tech", _brands("frequent"), now=NOW)
    ev = inc["evidence"]
    assert ev["longform_weight"] == pytest.approx(5 / 8)
    assert inc["scenarios"]["conservative_inr"] >= 0.6 * ev["conservative_before_weighting_inr"]


def test_full_evidence_leaves_conservative_unweighted():
    inc = estimate_personal_income(_channel_data(_weekly_longform(n=10)), "tech", _brands("occasional"), now=NOW)
    assert inc["evidence"]["longform_weight"] == 1.0
    assert inc["scenarios"]["conservative_inr"] == inc["evidence"]["conservative_before_weighting_inr"]
    assert inc["coverage"] == "reasonable"


# ── Instagram brand posts as an income stream ────────────────────────────────

def _ig(per_month: float = 2.0, seen: int = 4, views: int = 1_000_000, posts_pm: float = 12.0) -> dict:
    return {"available": True, "sponsored_per_month": per_month, "sponsored_seen": seen,
            "views_per_sponsored_post": views, "posts_per_month": posts_pm, "posts_in_window": 20,
            "window_days": 50.0, "views_basis": "median plays of their recent reels", "brands": ["A"]}


def test_instagram_stream_reconciles_and_adds_to_gross():
    data = _channel_data(_weekly_longform())                       # India, not regional -> ₹200 per 1000 views
    without = estimate_personal_income(data, "entertainment", _brands(), now=NOW)
    with_ig = estimate_personal_income(data, "entertainment", _brands(), now=NOW, instagram=_ig())
    ig = with_ig["streams"]["instagram"]
    assert ig["price_per_post_inr"] == 200_000 and ig["base_inr"] == 400_000    # 2/mo × 1M views × ₹200/1000
    assert with_ig["gross_business_inr"] == pytest.approx(without["gross_business_inr"] + 400_000, abs=3)
    assert with_ig["platforms_priced"] == ["youtube", "instagram"]
    assert "instagram" not in without["streams"] and without["platforms_priced"] == ["youtube"]
    s = with_ig["streams"]
    gross = sum(s[k]["base_inr"] for k in ("adsense", "sponsorship", "affiliate", "instagram"))
    take_home = gross - with_ig["operating_cost"]["monthly_opex_inr"] - with_ig["tax"]["monthly_inr"]["base"]
    assert with_ig["scenarios"]["base_inr"] == pytest.approx(take_home, abs=4)


def test_one_instagram_deal_cannot_carry_the_floor():
    data = _channel_data(_weekly_longform())
    full = estimate_personal_income(data, "entertainment", _brands(), now=NOW, instagram=_ig(seen=4))
    thin = estimate_personal_income(data, "entertainment", _brands(), now=NOW, instagram=_ig(seen=1))
    assert full["scenarios"]["base_inr"] == thin["scenarios"]["base_inr"]            # the estimate is the same
    assert thin["scenarios"]["conservative_inr"] < full["scenarios"]["conservative_inr"]
    assert thin["evidence"]["instagram_weight"] == 0.25 and thin["coverage"] == "partial"


def test_unavailable_instagram_changes_nothing():
    data = _channel_data(_weekly_longform())
    a = estimate_personal_income(data, "tech", _brands(), now=NOW)
    b = estimate_personal_income(data, "tech", _brands(), now=NOW, instagram={"available": False})
    assert a == b
