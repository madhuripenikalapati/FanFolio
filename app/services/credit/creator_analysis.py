"""
LLM creator analysis — a qualitative underwriting note (OpenAI).

IMPORTANT: this is a SEPARATE narrative layer. It explains the creator and the
score in plain language for a human underwriter; it does NOT compute or change
the score. The score stays 100% deterministic and auditable. The LLM only reads
the real data we already collected and the deterministic result, and writes a
concise, honest note grounded in those numbers.
"""

from __future__ import annotations

import json

import httpx

from app.core.config import settings

_SYSTEM = (
    "You are a credit analyst for a lender that underwrites content creators. "
    "You are given a creator's REAL collected data and a deterministic credit "
    "score that was already computed by a separate engine. Write a short, honest "
    "underwriting note grounded ONLY in the provided numbers. Do not invent facts, "
    "do not restate the score as your own opinion, and do not contradict the "
    "decision. Focus on income durability (will their income hold over a loan "
    "term), platform concentration, growth, and reputation. "
    'Return STRICT JSON: {"profile": str (1-2 sentences on who they are and reach), '
    '"income_outlook": str (1-2 sentences, will income hold/grow/fall and why), '
    '"strengths": [str, ...] (2-4, lending-relevant), '
    '"risks": [str, ...] (2-4, lending-relevant)}'
)


async def analyze_creator(summary: dict, scored: dict, timeout: float = 25.0) -> dict:
    key = (settings.openai_api_key or "").strip()
    if not key:
        return {"available": False}

    platforms = summary.get("platforms", {}) or {}
    context = {
        "creator": summary.get("channel"),
        "niche": summary.get("niche"),
        "platform_audiences": platforms.get("audiences"),
        "platform_concentration_pct": platforms.get("max_platform_share_pct"),
        "youtube_engagement_pct": summary.get("engagement_rate_pct"),
        "youtube_growth_trend_pct": summary.get("velocity_trend_pct"),
        "estimated_monthly_income_usd": summary.get("estimated_monthly_income_usd"),
        "controversy_flags": (summary.get("controversy") or {}).get("flags"),
        "credit_score": scored.get("credit_score"),
        "risk_band": scored.get("risk_band_label"),
        "decision": scored.get("decision"),
        "predicted_income_floor_inr": (scored.get("income_forecast") or {}).get("psmi_inr"),
        "income_direction": (scored.get("income_forecast") or {}).get("direction"),
        "top_adverse": [r.get("factor") for r in scored.get("reason_codes", {}).get("adverse_action", [])][:3],
        "top_strengths": [r.get("factor") for r in scored.get("reason_codes", {}).get("strengths", [])][:3],
    }

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": settings.openai_model or "gpt-4o-mini",
                    "messages": [
                        {"role": "system", "content": _SYSTEM},
                        {"role": "user", "content": json.dumps(context)},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.3,
                    "max_tokens": 450,
                },
            )
        if resp.status_code != 200:
            return {"available": False}
        content = resp.json()["choices"][0]["message"]["content"]
        data = json.loads(content)
        return {
            "available": True,
            "model": settings.openai_model or "gpt-4o-mini",
            "profile": data.get("profile"),
            "income_outlook": data.get("income_outlook"),
            "strengths": data.get("strengths", [])[:4],
            "risks": data.get("risks", [])[:4],
        }
    except Exception:
        return {"available": False}
