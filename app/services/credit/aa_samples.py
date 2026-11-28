"""
Sample Account Aggregator transaction sets — SANDBOX ONLY.

Generates deterministic 6-month deposit-account statements for three creator
profiles so the AA consent → fetch flow produces realistic verified-income
numbers without a real FIP. Replace this module's output with live AA FIP data
(same transaction shape) to go to production — `analyze_statements` is unchanged.
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from typing import Any

# How a YouTube ad-revenue wire is shown here. Payer is Google Asia Pacific Pte. Ltd.;
# the surrounding narration format is illustrative — real text varies by bank.
_YT = "INWARD REMITTANCE GOOGLE ASIA PACIFIC PTE LTD"

# profile -> (monthly income band, income jitter, monthly EMI, bounces, starting balance, spend ratio)
_PROFILES: dict[str, dict[str, Any]] = {
    "prime":  {"income": 330_000, "jitter": 0.10, "emi": 60_000, "bounces": 0, "start_bal": 250_000, "spend": 0.45,
               "payouts": [_YT, "Brand deal — retainer", "Stripe affiliate"]},
    "thin":   {"income": 55_000,  "jitter": 0.45, "emi": 0,      "bounces": 0, "start_bal": 18_000,  "spend": 0.80,
               "payouts": ["Instagram bonus", "UPI collection", "Affiliate payout"]},
    "over":   {"income": 75_000,  "jitter": 0.55, "emi": 45_000, "bounces": 4, "start_bal": 9_000,   "spend": 0.95,
               "payouts": ["Brand deal", _YT]},
}

_FIP = {"prime": "HDFC Bank", "thin": "Kotak 811", "over": "ICICI Bank"}


def available_accounts(sample: str) -> list[dict]:
    fip = _FIP.get(sample, "HDFC Bank")
    tail = {"prime": "4821", "thin": "7730", "over": "1192"}.get(sample, "0000")
    return [{"fip_name": fip, "masked_account": f"XXXXXX{tail}", "account_type": "SAVINGS"}]


def generate_transactions(sample: str, months: int = 6, today: date | None = None) -> list[dict]:
    cfg = _PROFILES.get(sample, _PROFILES["prime"])
    rnd = random.Random(f"{sample}-{months}")        # deterministic per profile
    today = today or date(2026, 11, 1)
    start = (today.replace(day=1) - timedelta(days=months * 31)).replace(day=1)

    txns: list[dict] = []
    balance = float(cfg["start_bal"])
    bounces_left = cfg["bounces"]

    # walk month by month
    cursor = start
    for _ in range(months):
        y, m = cursor.year, cursor.month
        # ── income: 1-3 payouts landing early/mid month ──────────────────────
        month_income = cfg["income"] * (1 + rnd.uniform(-cfg["jitter"], cfg["jitter"]))
        payouts = cfg["payouts"]
        splits = _split(month_income, len(payouts), rnd)
        for i, amt in enumerate(splits):
            day = min(28, 3 + i * 9 + rnd.randint(0, 3))
            balance += amt
            txns.append(_txn(date(y, m, day), amt, "CREDIT", payouts[i], balance))

        # ── EMI (recurring, same amount each month) ──────────────────────────
        if cfg["emi"] > 0:
            balance -= cfg["emi"]
            txns.append(_txn(date(y, m, 5), cfg["emi"], "DEBIT", "EMI / loan instalment", balance))

        # ── living spends spread across the month ────────────────────────────
        spend_total = month_income * cfg["spend"]
        for _k in range(rnd.randint(6, 10)):
            amt = round(spend_total / 8 * rnd.uniform(0.5, 1.5), 2)
            day = rnd.randint(1, 28)
            balance -= amt
            txns.append(_txn(date(y, m, day), amt, "DEBIT", "UPI / card spend", balance))

        # ── bounce when balance runs thin ────────────────────────────────────
        if bounces_left > 0 and balance < 5000:
            txns.append(_txn(date(y, m, 27), 1500, "DEBIT", "ECS RTN charges — insufficient funds",
                             balance, category="BOUNCE"))
            bounces_left -= 1

        cursor = date(y + (m // 12), (m % 12) + 1, 1)

    return sorted(txns, key=lambda t: t["date"])


def _split(total: float, n: int, rnd: random.Random) -> list[float]:
    if n <= 1:
        return [round(total, 2)]
    weights = [rnd.uniform(0.5, 1.5) for _ in range(n)]
    s = sum(weights)
    return [round(total * w / s, 2) for w in weights]


def _txn(d: date, amount: float, typ: str, narration: str, balance: float, category: str | None = None) -> dict:
    t = {"date": d.isoformat(), "amount": round(amount, 2), "type": typ,
         "narration": narration, "balance": round(balance, 2)}
    if category:
        t["category"] = category
    return t
