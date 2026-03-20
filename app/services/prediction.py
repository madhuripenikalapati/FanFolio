"""
Prediction engine for FanFolio.

Pipeline:
  1. compute_regression(videos)  — linear regression on long-form views ordered by date
  2. blend_scores(rules, llm_adj, weight) — dynamic weighted blend
  3. build_prediction(...)        — final prediction output
"""

import math
from datetime import datetime


# ---------------------------------------------------------------------------
# 1. Regression engine
# ---------------------------------------------------------------------------

def compute_regression(videos: list) -> dict:
    """
    Run linear regression on long-form video view counts ordered by upload date
    (oldest → newest). Returns slope, R², trajectory direction, confidence,
    and next-video P10/P50/P90 forecast.
    """
    long_form = [v for v in (videos or []) if not v.get("is_short")]

    # Sort oldest first by published_at
    def _parse_date(v):
        try:
            return datetime.fromisoformat(v.get("published_at", "").replace("Z", "+00:00"))
        except Exception:
            return datetime.min

    long_form_sorted = sorted(long_form, key=_parse_date)
    view_counts = [v.get("view_count", 0) or 0 for v in long_form_sorted]

    n = len(view_counts)

    if n < 3:
        return {
            "available": False,
            "reason": f"Not enough long-form videos for regression (need ≥3, got {n})",
            "videos_used": n,
        }

    # --- OLS linear regression: y = a + b*x where x = video index ---
    x = list(range(n))
    y = view_counts

    x_mean = sum(x) / n
    y_mean = sum(y) / n

    ss_xy = sum((xi - x_mean) * (yi - y_mean) for xi, yi in zip(x, y))
    ss_xx = sum((xi - x_mean) ** 2 for xi in x)
    ss_yy = sum((yi - y_mean) ** 2 for yi in y)

    slope = ss_xy / ss_xx if ss_xx > 0 else 0.0

    # R² — goodness of fit
    if ss_yy > 0:
        r_squared = round((ss_xy ** 2) / (ss_xx * ss_yy), 3)
    else:
        r_squared = 0.0

    # Slope as % of mean views (normalised)
    slope_pct = round((slope / max(1, y_mean)) * 100, 2)

    # Direction
    if slope_pct > 5:
        direction = "growing"
    elif slope_pct < -5:
        direction = "declining"
    else:
        direction = "stable"

    # Regression confidence — based on R² and sample size
    if r_squared >= 0.7 and n >= 10:
        reg_confidence = "high"
    elif r_squared >= 0.4 and n >= 5:
        reg_confidence = "medium"
    else:
        reg_confidence = "low"

    # --- Next-video forecast: predict view_count at index n ---
    intercept = y_mean - slope * x_mean
    next_predicted = max(0, round(intercept + slope * n))

    # Residuals for uncertainty band
    residuals = [abs(yi - (intercept + slope * xi)) for xi, yi in zip(x, y)]
    sorted_res = sorted(residuals)
    p90_res = sorted_res[min(len(sorted_res) - 1, int(len(sorted_res) * 0.90))]
    p10_res = sorted_res[max(0, int(len(sorted_res) * 0.10) - 1)]

    next_p10 = max(0, round(next_predicted - p90_res))
    next_p50 = next_predicted
    next_p90 = max(0, round(next_predicted + p90_res))

    # Trend acceleration — compare first-half vs second-half slopes
    half = n // 2
    if half >= 2:
        first_half_avg = sum(view_counts[:half]) / half
        second_half_avg = sum(view_counts[half:]) / (n - half)
        acceleration_pct = round(
            (second_half_avg - first_half_avg) / max(1, first_half_avg) * 100, 1
        )
    else:
        acceleration_pct = 0.0

    return {
        "available": True,
        "videos_used": n,
        "slope_views_per_video": round(slope, 1),
        "slope_pct": slope_pct,
        "r_squared": r_squared,
        "direction": direction,
        "confidence": reg_confidence,
        "acceleration_pct": acceleration_pct,
        "next_video_forecast": {
            "p10": next_p10,
            "p50": next_p50,
            "p90": next_p90,
        },
        "note": f"Linear regression on {n} long-form videos. R²={r_squared:.2f}, slope={slope_pct:+.1f}%/video.",
    }


# ---------------------------------------------------------------------------
# 2. Dynamic blend weights
# ---------------------------------------------------------------------------

def compute_blend_weight(overall_confidence: float) -> dict:
    """
    Return rules/LLM blend weights based on signal quality confidence.
    Higher confidence → trust LLM adjustments more.
      ≥ 80 → 60/40 (rules/LLM)
      ≥ 60 → 70/30
      < 60 → 80/20
    """
    if overall_confidence >= 80:
        rules_w, llm_w = 0.60, 0.40
        label = "balanced (high signal quality)"
    elif overall_confidence >= 60:
        rules_w, llm_w = 0.70, 0.30
        label = "rules-leaning (medium signal quality)"
    else:
        rules_w, llm_w = 0.80, 0.20
        label = "rules-dominant (low signal quality)"

    return {
        "rules_weight": rules_w,
        "llm_weight": llm_w,
        "label": label,
        "overall_confidence_used": overall_confidence,
    }


# ---------------------------------------------------------------------------
# 3. Score blending
# ---------------------------------------------------------------------------

def blend_scores(rules_scores: dict, llm_adjustments: dict, blend: dict) -> dict:
    """
    Blend rules-based scores with LLM judge adjustments.
    LLM adjustments are ±20pt deltas per category.
    Final = rules_score * rules_w + (rules_score + adjustment) * llm_w
    Clamped to [0, 100].
    """
    rules_w = blend["rules_weight"]
    llm_w = blend["llm_weight"]

    categories = ["growth", "engagement", "monetization", "consistency", "trend_alignment", "platform_risk"]
    blended = {}
    reasoning = {}

    for cat in categories:
        base = rules_scores.get(cat, 50)
        adj = llm_adjustments.get(f"{cat}_adjustment", 0) or 0
        # Clamp adjustment to ±20
        adj = max(-20, min(20, adj))
        llm_score = base + adj
        final = round(rules_w * base + llm_w * llm_score)
        final = max(0, min(100, final))
        blended[cat] = final
        if adj != 0:
            reasoning[cat] = llm_adjustments.get(f"{cat}_reasoning", f"LLM adjustment: {adj:+d}pts")

    # Recompute overall with same weights as rules engine
    blended["overall"] = round(
        blended["growth"] * 0.25
        + blended["engagement"] * 0.20
        + blended["consistency"] * 0.15
        + blended["monetization"] * 0.20
        + blended["trend_alignment"] * 0.10
        + blended["platform_risk"] * 0.10
    )

    return {
        "scores": blended,
        "blend_applied": blend,
        "llm_adjustment_reasoning": reasoning,
    }


# ---------------------------------------------------------------------------
# 4. Final prediction builder
# ---------------------------------------------------------------------------

def build_prediction(
    regression: dict,
    blended_result: dict,
    llm_judgment: dict,
    youtube_data: dict,
    blend: dict,
) -> dict:
    """
    Combine regression trajectory + blended scores into a final prediction.
    """
    scores = blended_result.get("scores", {})
    overall = scores.get("overall", 50)

    # --- Trajectory multiplier from regression ---
    reg = regression
    traj_mult = 1.0
    if reg.get("available"):
        direction = reg.get("direction", "stable")
        r2 = reg.get("r_squared", 0)
        slope_pct = reg.get("slope_pct", 0)

        # Scale multiplier based on slope magnitude, dampened by R²
        if direction == "growing":
            # Cap at +40% upside
            traj_mult = 1.0 + min(0.40, (slope_pct / 100) * r2)
        elif direction == "declining":
            # Floor at -40% downside
            traj_mult = 1.0 + max(-0.40, (slope_pct / 100) * r2)
        # stable → 1.0

    # --- Score-based sentiment multiplier ---
    # Overall score 50 = neutral (1.0×), 100 = +20%, 0 = -20%
    sentiment_mult = 1.0 + (overall - 50) / 250  # ±0.20 range

    combined_mult = round(traj_mult * sentiment_mult, 3)

    # --- Apply to base P10/P50/P90 from YouTube metrics ---
    metrics = (youtube_data or {}).get("metrics", {})
    base_p10 = metrics.get("p10_views", 0) or 0
    base_p50 = metrics.get("p50_views", 0) or 0
    base_p90 = metrics.get("p90_views", 0) or 0

    # Prefer regression next-video forecast if available and R² is decent
    if reg.get("available") and reg.get("r_squared", 0) >= 0.4:
        forecast_source = "regression"
        nv = reg["next_video_forecast"]
        pred_p10 = round(nv["p10"] * sentiment_mult)
        pred_p50 = round(nv["p50"] * sentiment_mult)
        pred_p90 = round(nv["p90"] * sentiment_mult)
    else:
        forecast_source = "historical_adjusted"
        pred_p10 = round(base_p10 * combined_mult)
        pred_p50 = round(base_p50 * combined_mult)
        pred_p90 = round(base_p90 * combined_mult)

    # --- Confidence label ---
    if reg.get("available") and reg.get("confidence") == "high" and blend["overall_confidence_used"] >= 70:
        pred_confidence = "high"
    elif reg.get("available") and reg.get("confidence") in ("medium", "high"):
        pred_confidence = "medium"
    else:
        pred_confidence = "low"

    # --- Horizon labels ---
    horizon_note = "Next-video view forecast (short-term, ~30-day horizon)"

    return {
        "predicted_views": {
            "p10": pred_p10,
            "p50": pred_p50,
            "p90": pred_p90,
            "source": forecast_source,
            "combined_multiplier": combined_mult,
            "horizon_note": horizon_note,
        },
        "trajectory": {
            "direction": reg.get("direction", "unknown") if reg.get("available") else "unknown",
            "slope_pct_per_video": reg.get("slope_pct") if reg.get("available") else None,
            "r_squared": reg.get("r_squared") if reg.get("available") else None,
            "acceleration_pct": reg.get("acceleration_pct") if reg.get("available") else None,
            "regression_confidence": reg.get("confidence") if reg.get("available") else "unavailable",
            "regression_note": reg.get("note") if reg.get("available") else reg.get("reason"),
        },
        "blended_scores": scores,
        "blend_metadata": blend,
        "llm_judgment_applied": bool(llm_judgment and "error" not in llm_judgment),
        "prediction_confidence": pred_confidence,
        "llm_adjustment_reasoning": blended_result.get("llm_adjustment_reasoning", {}),
    }
