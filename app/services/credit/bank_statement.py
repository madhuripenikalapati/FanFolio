"""
Bank-statement analyzer — turns Account Aggregator transaction data into the
verified cash-flow features the credit engine consumes.

This is the real, reusable piece: feed it AA FIP transactions (deposit-account
schema: amount, CREDIT/DEBIT, timestamp, narration, running balance) and it
derives verified monthly income, income stability, FOIR obligations, bounce
count, average balance and surplus.

Design choice (per the "ground it in real data, don't keyword-stack" principle):
income and stability come from *actual monthly transaction totals and their
recurrence*, not from guessing what each narration means. Recurring obligations
are found by amount-recurrence across months; bounces are read from the bank's
own factual transaction markers, not inferred.

Platform payouts follow the same rule: a credit is attributed to a platform only
by WHO PAID IT — the remitter named on the bank's own record (e.g. YouTube ad
revenue is wired by Google Asia Pacific Pte. Ltd.). That is a fact in the
statement, not a guess at meaning. It gives the creator's actual, settled
platform income with no dependency on the platform's API or permissions.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from app.services.credit.engine import INR_PER_USD

# Transaction = {"date": "YYYY-MM-DD", "amount": float>0, "type": "CREDIT"|"DEBIT",
#                "narration": str, "balance": float, "category"?: str}

_BOUNCE_MARKERS = ("BOUNCE", "RETURN", "ECS RTN", "INSUFFICIENT", "NACH RTN", "CHQ RTN")

# Platform -> legal entities that remit its creator payouts. Matched against the
# transaction's `counterparty` when the AA/FIP supplies one, else its narration.
# India: AdSense / YouTube earnings are paid by wire from Google Asia Pacific Pte.
# Ltd. (Singapore). The exact narration text varies by bank and is NOT yet
# confirmed against real statements — extend this from real AA data, and add other
# platforms' paying entities the same way once seen.
_PLATFORM_PAYERS: dict[str, tuple[str, ...]] = {
    "youtube": ("GOOGLE ASIA PACIFIC",),
}


def _parse_date(s: str) -> date:
    return datetime.strptime(s[:10], "%Y-%m-%d").date()


def _month_key(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = pct / 100.0 * (len(sorted_vals) - 1)
    lo = int(rank)
    frac = rank - lo
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def _is_bounce(txn: dict) -> bool:
    if (txn.get("category") or "").upper() == "BOUNCE":
        return True
    narr = (txn.get("narration") or "").upper()
    return any(m in narr for m in _BOUNCE_MARKERS)


def _paying_platform(txn: dict) -> str | None:
    """Which platform paid this credit, by the remitter named on the record."""
    payer = " ".join(str(txn.get(k) or "") for k in ("counterparty", "narration")).upper()
    for platform, entities in _PLATFORM_PAYERS.items():
        if any(e in payer for e in entities):
            return platform
    return None


def _platform_payouts(by_platform: dict[str, list[tuple[date, float]]], months: list[str],
                      total_credits: float) -> dict[str, Any]:
    """Per-platform settled income: what actually landed, month by month.

    `median` is the typical month and `min` the worst month ACROSS THE WHOLE WINDOW
    — a month with no payout counts as zero (platforms hold payouts below a
    threshold), because a lender has to plan for those months too.
    """
    out: dict[str, Any] = {}
    for platform, payouts in by_platform.items():
        monthly: dict[str, float] = defaultdict(float)
        for d, amt in payouts:
            monthly[_month_key(d)] += amt
        series = [monthly.get(m, 0.0) for m in months]
        out[platform] = {
            "payout_count": len(payouts),
            "months_with_payout": sum(1 for v in series if v > 0),
            "months_covered": len(months),
            "monthly_series": {m: round(monthly.get(m, 0.0)) for m in months},
            "median_monthly_inr": round(statistics.median(series), 2),
            "min_monthly_inr": round(min(series), 2),
            "total_inr": round(sum(series), 2),
            "share_of_income_pct": round(sum(series) / total_credits * 100.0, 1) if total_credits > 0 else 0.0,
            "last_payout_date": max(d for d, _ in payouts).isoformat(),
        }
    return out


def _estimate_check(verified_median: float, estimated: float | None) -> dict[str, Any] | None:
    """Verified platform income vs the public-data estimate made before the bank was linked."""
    if not estimated or estimated <= 0:
        return None
    ratio = verified_median / estimated
    return {
        "estimated_adsense_monthly_inr": round(estimated, 2),
        "verified_youtube_median_monthly_inr": round(verified_median, 2),
        "verified_to_estimate_ratio": round(ratio, 3),
        "note": ("Bank deposits are the truth; the ratio shows how far the public-data estimate was "
                 "off. Collect these to calibrate the estimator's RPM constants."),
    }


def analyze_statements(transactions: list[dict],
                       estimated_adsense_monthly_inr: float | None = None) -> dict[str, Any]:
    """
    Derive verified cash-flow features from a list of AA transactions.
    Returns an analysis dict plus a `feature_patch` ready to merge into
    CreditFeatures before scoring.

    `estimated_adsense_monthly_inr` (optional) is the pre-screen's AdSense estimate
    for the same creator; when given, it is compared with the YouTube payouts found.
    """
    txns = sorted(
        ({**t, "_d": _parse_date(t["date"])} for t in transactions if t.get("date")),
        key=lambda t: t["_d"],
    )
    if not txns:
        return {"months_covered": 0, "feature_patch": {}, "summary": "no transactions"}

    credits_by_month: dict[str, float] = defaultdict(float)
    debits_by_month: dict[str, float] = defaultdict(float)
    debit_amounts_by_month: dict[float, set] = defaultdict(set)  # rounded amount -> set of months
    bounce_count = 0
    payouts_by_platform: dict[str, list[tuple[date, float]]] = defaultdict(list)

    for t in txns:
        mk = _month_key(t["_d"])
        amt = float(t["amount"])
        if t["type"].upper() == "CREDIT":
            if (t.get("category") or "").upper() != "TRANSFER":  # ignore self-transfers
                credits_by_month[mk] += amt
                platform = _paying_platform(t)
                if platform:
                    payouts_by_platform[platform].append((t["_d"], amt))
        else:
            debits_by_month[mk] += amt
            rounded = round(amt / 100.0) * 100.0            # cluster near-equal debits
            if rounded >= 1000:
                debit_amounts_by_month[rounded].add(mk)
            if _is_bounce(t):
                bounce_count += 1

    months = sorted(set(credits_by_month) | set(debits_by_month))
    n_months = len(months)

    # ── Income from actual monthly credit totals ─────────────────────────────
    income_series = sorted(credits_by_month.get(m, 0.0) for m in months)
    inc_p10 = _percentile(income_series, 10)
    inc_p50 = _percentile(income_series, 50)
    inc_p90 = _percentile(income_series, 90)

    # Stability from the dispersion of the monthly income series (grounded).
    mean_income = statistics.fmean(income_series) if income_series else 0.0
    if mean_income > 0 and len(income_series) > 1:
        cv = statistics.pstdev(income_series) / mean_income
        consistency = max(0.0, min(100.0, 100.0 * (1.0 - cv)))
    else:
        cv, consistency = 0.0, 50.0
    volatility = 100.0 - consistency

    # ── Recurring obligations (EMI/rent) by amount-recurrence across months ──
    recurring = []
    monthly_obligations = 0.0
    recur_threshold = max(2, round(n_months * 0.5))
    for amount, mset in debit_amounts_by_month.items():
        if len(mset) >= recur_threshold:
            recurring.append({"amount_inr": amount, "months_seen": len(mset)})
            monthly_obligations += amount
    recurring.sort(key=lambda r: -r["amount_inr"])

    # ── Average daily balance over the covered window ────────────────────────
    avg_daily_balance = _avg_daily_balance(txns)

    # ── Net monthly surplus (median across months) ───────────────────────────
    surpluses = [credits_by_month.get(m, 0.0) - debits_by_month.get(m, 0.0) for m in months]
    net_surplus = statistics.median(surpluses) if surpluses else 0.0

    current_foir = (monthly_obligations / inc_p50) if inc_p50 > 0 else None

    # ── Platform payouts: actual settled income by who paid it ───────────────
    platform_payouts = _platform_payouts(payouts_by_platform, months, sum(credits_by_month.values()))
    youtube = platform_payouts.get("youtube")
    estimate_check = _estimate_check(youtube["median_monthly_inr"] if youtube else 0.0,
                                     estimated_adsense_monthly_inr)

    feature_patch = {
        # Verified income (set INR + USD proxy so every income pillar reflects it)
        "bank_verified_monthly_income_inr": round(inc_p50, 2),
        "monthly_income_usd_p10": round(inc_p10 / INR_PER_USD, 2),
        "monthly_income_usd_p50": round(inc_p50 / INR_PER_USD, 2),
        "monthly_income_usd_p90": round(inc_p90 / INR_PER_USD, 2),
        "income_consistency": round(consistency, 1),
        "income_volatility": round(volatility, 1),
        # Affordability / cash-flow
        "monthly_obligations_inr": round(monthly_obligations, 2),
        "bounce_count_6m": bounce_count,
        "avg_daily_balance_inr": round(avg_daily_balance, 2),
        "net_monthly_surplus_inr": round(net_surplus, 2),
        # Verified bank data materially raises confidence
        "data_confidence": min(95.0, 60.0 + n_months * 5.0),
        "data_points": len(txns),
    }

    return {
        "mode": "SANDBOX_SIMULATION",
        "months_covered": n_months,
        "monthly_income_series": {m: round(credits_by_month.get(m, 0.0)) for m in months},
        "verified_monthly_income_inr": round(inc_p50, 2),
        "income_floor_inr": round(inc_p10, 2),
        "income_ceiling_inr": round(inc_p90, 2),
        "income_consistency": round(consistency, 1),
        "monthly_obligations_inr": round(monthly_obligations, 2),
        "current_foir": round(current_foir, 3) if current_foir is not None else None,
        "bounce_count": bounce_count,
        "avg_daily_balance_inr": round(avg_daily_balance, 2),
        "net_monthly_surplus_inr": round(net_surplus, 2),
        "recurring_obligations": recurring,
        # {} when no known platform payer appears — reported, never penalised
        # (payouts may be below the platform's threshold or land in another account).
        "platform_payouts": platform_payouts,
        "estimate_check": estimate_check,
        "transaction_count": len(txns),
        "feature_patch": feature_patch,
    }


def _avg_daily_balance(txns: list[dict]) -> float:
    """Average of the running balance over each day in the covered window."""
    balances = [(t["_d"], float(t["balance"])) for t in txns if t.get("balance") is not None]
    if not balances:
        return 0.0
    start, end = balances[0][0], balances[-1][0]
    total_days = (end - start).days + 1
    if total_days <= 1:
        return balances[-1][1]
    # last balance seen on or before each day
    daily_sum = 0.0
    idx = 0
    last_bal = balances[0][1]
    d = start
    while d <= end:
        while idx < len(balances) and balances[idx][0] <= d:
            last_bal = balances[idx][1]
            idx += 1
        daily_sum += last_bal
        d += timedelta(days=1)
    return daily_sum / total_days
