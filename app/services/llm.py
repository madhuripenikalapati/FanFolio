import json
import re

from openai import AsyncOpenAI

from app.core.config import settings

# LLM client — Groq (primary), OpenAI-compatible
_llm_client = AsyncOpenAI(
    api_key=settings.groq_api_key,
    base_url="https://api.groq.com/openai/v1",
)

SYSTEM_PROMPT = """You are FanFolio's AI underwriter analyzing content creators as investment opportunities.
Given raw signals from multiple data sources:
1. Detect life events from video titles/news (marriage, baby, health, burnout, milestones)
2. Assess controversies — bullish (drove growth) or bearish (reputational damage)
3. Write a concise 2-3 paragraph investment thesis

Be nuanced. Controversy is not always bad.
Always respond in valid JSON only — no markdown, no explanation outside the JSON."""

JUDGE_SYSTEM_PROMPT = """You are FanFolio's scoring judge. You review rules-based scores for a content creator
and apply small, data-grounded adjustments (±20 points max per category).

Rules:
- ONLY adjust when you have clear evidence from the signals provided.
- Do NOT hallucinate adjustments. If signals are weak/missing, set adjustment to 0.
- Adjustments must stay within [-20, +20] per category.
- Always respond in valid JSON only — no markdown, no explanation outside the JSON."""


async def synthesize(creator_name: str, all_signals: dict) -> dict:
    """
    Rules-based scores (always) + LLM narrative/life events (when available).
    Scores are NEVER from LLM — they come from rules only.
    """
    # Step 1: Always compute rules-based scores
    result = _rules_synthesize(creator_name, all_signals)

    # Step 2: Try LLM for narrative, life events, controversy only
    try:
        llm = await _llm_narrative(creator_name, all_signals)
        if llm and "error" not in llm:
            result["narrative"] = llm.get("narrative", result["narrative"])
            result["life_events"] = llm.get("life_events", result["life_events"])
            result["controversy_signals"] = llm.get("controversy_signals", result["controversy_signals"])
            # Merge bullish/risk signals from both sources
            result["bullish_signals"] = _merge_unique(
                result["bullish_signals"], llm.get("bullish_signals", [])
            )
            result["risk_flags"] = _merge_unique(
                result["risk_flags"], llm.get("risk_flags", [])
            )
            result["synthesis_method"] = "rules_scores+llm_narrative"
    except Exception:
        result["synthesis_method"] = "rules_based"

    return result


def _merge_unique(a: list, b: list) -> list:
    seen = set()
    merged = []
    for item in a + b:
        key = item.lower()
        if key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


async def _llm_narrative(creator_name: str, all_signals: dict) -> dict:
    """Ask LLM ONLY for narrative, life events, controversy. No scores."""
    prompt = f"""Analyze this content creator: {creator_name}

Signals collected:
{json.dumps(all_signals, indent=2, default=str)[:10000]}

Return ONLY this JSON structure:
{{
  "life_events": [
    {{"event": "string", "detected_from": "string", "date_approx": "string", "impact": "positive|negative|neutral"}}
  ],
  "controversy_signals": [
    {{"description": "string", "source": "string", "rating": "bullish|bearish|neutral", "reasoning": "string"}}
  ],
  "risk_flags": ["string"],
  "bullish_signals": ["string"],
  "narrative": "2-3 paragraph investment thesis"
}}"""

    response = await _llm_client.chat.completions.create(
        model=settings.groq_model,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        temperature=0.3,
    )
    raw = response.choices[0].message.content
    raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
    raw = re.sub(r"\s*```$", "", raw.strip())
    return json.loads(raw)


def _rules_synthesize(creator_name: str, all_signals: dict) -> dict:
    """
    Fully rules-based scoring — grounded in real data, no hallucination risk.
    Always runs. LLM narrative is layered on top.
    """
    youtube = all_signals.get("youtube", {})
    trends = all_signals.get("google_trends", {})
    news = all_signals.get("news", {})
    instagram = all_signals.get("instagram", {})
    social = all_signals.get("social", {})

    metrics = youtube.get("metrics", {})
    channel = youtube.get("channel", {})

    # --- Growth score (0-100) ---
    view_growth = metrics.get("growth_signal_pct", 0) or 0
    if view_growth > 20:
        growth_score = 90
    elif view_growth > 10:
        growth_score = 75
    elif view_growth > 0:
        growth_score = 60
    elif view_growth > -10:
        growth_score = 50
    else:
        growth_score = 25

    # --- Engagement score (0-100) ---
    er = metrics.get("engagement_rate_pct", 0) or 0
    if er > 10:
        engagement_score = 95
    elif er > 5:
        engagement_score = 80
    elif er > 2:
        engagement_score = 65
    elif er > 1:
        engagement_score = 50
    else:
        engagement_score = 30

    # --- Consistency score (0-100) ---
    cadence = metrics.get("upload_cadence_days", 7) or 7
    if cadence <= 3:
        consistency_score = 95
    elif cadence <= 7:
        consistency_score = 80
    elif cadence <= 14:
        consistency_score = 60
    elif cadence <= 30:
        consistency_score = 40
    else:
        consistency_score = 20

    # --- Trend alignment score (0-100) ---
    trend_value = trends.get("current_score", 0) or 0
    trend_dir = trends.get("trend_direction", "")
    if trend_value > 75:
        trend_score = 90
    elif trend_value > 50:
        trend_score = 70
    elif trend_value > 25:
        trend_score = 55
    elif trend_value > 0:
        trend_score = 40
    else:
        trend_score = 50  # no data — neutral
    if trend_dir == "rising":
        trend_score = min(100, trend_score + 10)
    elif trend_dir == "declining":
        trend_score = max(0, trend_score - 10)

    # --- Monetization score (0-100) ---
    description = (channel.get("description") or "").lower()
    keywords = (channel.get("keywords") or "").lower()
    combined = description + " " + keywords
    monetization_signals = [
        "merch", "feastables", "course", "patreon", "sponsor", "brand",
        "shop", "store", "membership", "affiliate", "viewstats", "lunchly",
        "beast games", "snack", "software company",
    ]
    hit_count = sum(1 for w in monetization_signals if w in combined)
    monetization_score = min(95, 40 + hit_count * 10)
    ig_er = instagram.get("metrics", {}).get("engagement_rate_pct", 0) or 0
    if ig_er > 3:
        monetization_score = min(95, monetization_score + 10)

    # --- Platform risk score (0-100, higher = safer) ---
    subs = channel.get("subscriber_count", 0) or 0
    if subs > 10_000_000:
        platform_risk = 85
    elif subs > 1_000_000:
        platform_risk = 70
    elif subs > 100_000:
        platform_risk = 55
    else:
        platform_risk = 40

    # --- Overall (weighted) ---
    overall = round(
        growth_score * 0.25
        + engagement_score * 0.20
        + consistency_score * 0.15
        + monetization_score * 0.20
        + trend_score * 0.10
        + platform_risk * 0.10
    )

    # --- Life events: scan video titles ---
    life_events = []
    life_keywords = {
        "marriage": ["married", "wedding", "engaged", "engagement", "proposal"],
        "baby": ["baby", "pregnant", "pregnancy", "expecting", "newborn"],
        "health": ["surgery", "hospital", "sick", "cancer", "recovery"],
        "burnout": ["burnout", "quit", "leaving", "taking a break", "mental health"],
        "milestone": ["million subscribers", "anniversary", "years on youtube"],
    }
    for video in youtube.get("recent_videos", []):
        title = (video.get("title") or "").lower()
        for event_type, kws in life_keywords.items():
            if any(kw in title for kw in kws):
                life_events.append({
                    "event": event_type,
                    "detected_from": video.get("title"),
                    "date_approx": video.get("published_at", "")[:10],
                    "impact": "positive" if event_type in ("marriage", "baby", "milestone") else "neutral",
                })

    # --- Controversy: scan news ---
    controversy_signals = []
    controversy_kws = ["controversy", "drama", "scandal", "banned", "cancelled",
                       "lawsuit", "allegations", "backlash", "beef", "feud"]
    for article in news.get("news_articles", []):
        headline = (article.get("title") or "").lower()
        if any(kw in headline for kw in controversy_kws):
            controversy_signals.append({
                "description": article.get("title"),
                "source": article.get("source"),
                "rating": "neutral",
                "reasoning": "Detected via news headline — LLM review recommended",
            })

    # --- Bullish / risk flags ---
    bullish = []
    risk_flags = []

    if view_growth > 10:
        bullish.append(f"Strong view growth: +{view_growth:.1f}% (recent vs older videos)")
    if er > 5:
        bullish.append(f"High engagement rate: {er:.1f}%")
    if er > 2:
        bullish.append(f"Solid engagement rate: {er:.1f}%")
    if hit_count >= 3:
        bullish.append("Strong monetization diversification detected")
    if trend_value > 60:
        bullish.append(f"Currently trending on Google (score: {trend_value}/100)")
    if trend_dir == "rising":
        bullish.append("Google Trends direction: rising")
    if ig_er > 3:
        bullish.append(f"Strong Instagram engagement: {ig_er:.1f}%")
    tiktok_followers = social.get("tiktok", {}).get("metrics", {}).get("followers") or 0
    if tiktok_followers > 1_000_000:
        bullish.append(f"Strong TikTok presence: {tiktok_followers:,} followers")

    if cadence > 21:
        risk_flags.append(f"Slow upload cadence: every {cadence:.0f} days")
    if view_growth < -10:
        risk_flags.append(f"View decline: {view_growth:.1f}% recent vs older long-form videos")
    if controversy_signals:
        risk_flags.append(f"{len(controversy_signals)} controversy mention(s) in news")
    if trend_dir == "declining":
        risk_flags.append("Google Trends direction: declining")

    # --- Rules-based narrative (fallback if LLM unavailable) ---
    subs_fmt = f"{subs / 1_000_000:.1f}M" if subs >= 1_000_000 else f"{subs:,}"
    avg_views = metrics.get("avg_views", 0) or 0
    narrative = (
        f"{creator_name} is a content creator with {subs_fmt} subscribers averaging "
        f"{avg_views:,.0f} views per long-form video. "
        f"Engagement rate: {er:.1f}%. Upload cadence: every {cadence:.0f} days. "
        f"Growth momentum is {'strong' if growth_score >= 75 else 'moderate' if growth_score >= 50 else 'weak'}. "
        f"Monetization score {monetization_score}/100 — "
        f"{'mature diversification' if monetization_score >= 70 else 'developing revenue streams'}. "
        f"Overall investability: {overall}/100."
    )

    return {
        "life_events": life_events,
        "controversy_signals": controversy_signals,
        "scores": {
            "growth": growth_score,
            "engagement": engagement_score,
            "monetization": monetization_score,
            "consistency": consistency_score,
            "trend_alignment": trend_score,
            "platform_risk": platform_risk,
            "overall": overall,
        },
        "forecast_adjustment": {
            "p10_multiplier": 1.0,
            "p50_multiplier": 1.0,
            "p90_multiplier": 1.0,
            "reasoning": "Rules-based — no adjustment applied",
        },
        "risk_flags": risk_flags,
        "bullish_signals": bullish,
        "narrative": narrative,
        "synthesis_method": "rules_based",
    }


async def llm_judge(creator_name: str, rules_scores: dict, all_signals: dict) -> dict:
    """
    LLM-as-judge: reviews rules-based scores and returns ±20pt adjustments per category.
    Returns empty dict (with error key) if LLM unavailable — caller falls back to rules only.
    """
    prompt = f"""Creator: {creator_name}

Rules-based scores (0-100 each):
{json.dumps(rules_scores, indent=2)}

Supporting signals (summarised):
{json.dumps(all_signals, indent=2, default=str)[:8000]}

Review each score category. Return ONLY this JSON:
{{
  "growth_adjustment": <int -20 to +20>,
  "growth_reasoning": "<one sentence>",
  "engagement_adjustment": <int -20 to +20>,
  "engagement_reasoning": "<one sentence>",
  "monetization_adjustment": <int -20 to +20>,
  "monetization_reasoning": "<one sentence>",
  "consistency_adjustment": <int -20 to +20>,
  "consistency_reasoning": "<one sentence>",
  "trend_alignment_adjustment": <int -20 to +20>,
  "trend_alignment_reasoning": "<one sentence>",
  "platform_risk_adjustment": <int -20 to +20>,
  "platform_risk_reasoning": "<one sentence>",
  "overall_assessment": "<2-3 sentence summary of key factors not captured by rules>"
}}"""

    try:
        response = await _llm_client.chat.completions.create(
            model=settings.groq_model,
            messages=[
                {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
        )
        raw = response.choices[0].message.content
        raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
        raw = re.sub(r"\s*```$", "", raw.strip())
        result = json.loads(raw)
        # Normalise — ensure all adjustments are ints clamped to ±20
        for cat in ["growth", "engagement", "monetization", "consistency", "trend_alignment", "platform_risk"]:
            key = f"{cat}_adjustment"
            if key in result:
                result[key] = max(-20, min(20, int(result[key])))
        return result
    except Exception as e:
        return {"error": str(e)}


def compute_signal_quality(
    youtube_data: dict,
    instagram_data: dict,
    trends_data: dict,
    news_data: dict,
    social_data: dict,
    synthesis_method: str,
) -> dict:
    """
    Compute per-source confidence and overall data availability.
    """
    def _grade(data: dict, checks: list[tuple[str, int]]) -> tuple[str, int, list[str]]:
        """Grade a signal source. checks = [(key_path, points)]"""
        if not data or "error" in data:
            return "unavailable", 0, [data.get("error", "No data") if data else "Not collected"]
        score = 0
        notes = []
        for key, pts in checks:
            val = data
            for k in key.split("."):
                val = val.get(k, {}) if isinstance(val, dict) else None
            if val:
                score += pts
                notes.append(f"{key}: present")
        if score >= 80:
            status = "high"
        elif score >= 50:
            status = "medium"
        elif score > 0:
            status = "low"
        else:
            status = "unavailable"
        return status, score, notes

    yt_status, yt_conf, _ = _grade(youtube_data, [
        ("channel.subscriber_count", 30),
        ("metrics.avg_views", 20),
        ("metrics.engagement_rate_pct", 20),
        ("recent_videos", 30),
    ])
    videos_analyzed = (youtube_data or {}).get("metrics", {}).get("videos_analyzed", 0)
    lf = (youtube_data or {}).get("metrics", {}).get("long_form_count", 0)
    sh = (youtube_data or {}).get("metrics", {}).get("shorts_count", 0)

    ig_status, ig_conf, _ = _grade(instagram_data, [
        ("followers_count", 40),
        ("metrics.engagement_rate_pct", 40),
        ("recent_media", 20),
    ])

    tr_status, tr_conf, _ = _grade(trends_data, [
        ("current_score", 50),
        ("trend_direction", 30),
        ("top_related_queries", 20),
    ])

    news_count = len((news_data or {}).get("news_articles", [])) + len((news_data or {}).get("web_results", []))
    news_status = "high" if news_count >= 10 else "medium" if news_count >= 3 else "low" if news_count > 0 else "unavailable"
    news_conf = min(100, news_count * 8)

    tiktok = (social_data or {}).get("tiktok", {})
    twitter = (social_data or {}).get("twitter", {})
    tt_status, tt_conf, _ = _grade(tiktok, [
        ("metrics.followers", 60),
        ("metrics.total_likes", 40),
    ])
    tw_status, tw_conf, _ = _grade(twitter, [
        ("tweets_fetched", 50),
        ("metrics.avg_likes", 50),
    ])

    llm_conf = 75 if "llm" in synthesis_method else 0
    llm_status = "medium" if llm_conf > 0 else "unavailable"

    sources = {
        "youtube": {
            "status": yt_status, "confidence": yt_conf,
            "note": f"Official API — {videos_analyzed} videos ({lf} long-form, {sh} Shorts)",
        },
        "instagram": {
            "status": ig_status, "confidence": ig_conf,
            "note": "Scraped via Apify" if ig_status != "unavailable" else (instagram_data or {}).get("error", "Not available"),
        },
        "google_trends": {
            "status": tr_status, "confidence": tr_conf,
            "note": f"90-day trend score: {(trends_data or {}).get('current_score', 'N/A')}" if tr_status != "unavailable" else (trends_data or {}).get("error", "Rate limited"),
        },
        "news": {
            "status": news_status, "confidence": news_conf,
            "note": f"{news_count} articles/results found via NewsAPI + Serper",
        },
        "tiktok": {
            "status": tt_status, "confidence": tt_conf,
            "note": "Scraped via Apify" if tt_status != "unavailable" else (tiktok or {}).get("error", "Not available"),
        },
        "twitter": {
            "status": tw_status, "confidence": tw_conf,
            "note": f"{(twitter or {}).get('tweets_fetched', 0)} tweets scraped via Apify" if tw_status != "unavailable" else (twitter or {}).get("error", "Not available"),
        },
        "llm_synthesis": {
            "status": llm_status, "confidence": llm_conf,
            "note": f"Groq {settings.groq_model} — narrative and life events only" if llm_conf > 0 else "Unavailable — rules-based narrative used",
        },
    }

    available = [k for k, v in sources.items() if v["status"] != "unavailable"]
    unavailable = [k for k, v in sources.items() if v["status"] == "unavailable"]
    confs = [v["confidence"] for v in sources.values() if v["status"] != "unavailable"]
    overall_confidence = round(sum(confs) / len(confs)) if confs else 0

    return {
        "sources": sources,
        "available": available,
        "unavailable": unavailable,
        "overall_confidence": overall_confidence,
        "note": f"{len(available)} of {len(sources)} signal sources available. Scores are rules-based from verified data.",
    }


SHORTS_CPM = 0.05  # YouTube Shorts RPM ~$0.03–0.07 per 1000 views


def compute_revenue_proxy(youtube_data: dict, scores: dict) -> dict:
    channel = youtube_data.get("channel", {})
    metrics = youtube_data.get("metrics", {})
    videos = youtube_data.get("recent_videos", [])

    keywords = (channel.get("keywords") or "").lower()
    description = (channel.get("description") or "").lower()
    combined = keywords + " " + description

    niche = _detect_niche(combined)
    cpm_by_niche = {
        "finance": 12.0, "business": 9.0, "tech": 8.0,
        "education": 6.0, "health": 5.0, "beauty": 4.0,
        "food": 3.5, "entertainment": 3.0, "gaming": 3.0,
        "travel": 3.0, "general": 2.5,
    }
    cpm = cpm_by_niche.get(niche, 2.5)

    long_form = [v for v in videos if not v.get("is_short")]
    shorts = [v for v in videos if v.get("is_short")]

    total_observed = max(1, len(long_form) + len(shorts))
    total_cadence = metrics.get("upload_cadence_days") or 7
    total_per_month = max(1, round(30 / total_cadence))
    lf_per_month = max(0, round(total_per_month * len(long_form) / total_observed))
    sh_per_month = max(0, round(total_per_month * len(shorts) / total_observed))

    lf_avg = metrics.get("avg_views", 0) or 0
    lf_p10 = metrics.get("p10_views", 0) or 0
    lf_p50 = metrics.get("p50_views", 0) or 0
    lf_p90 = metrics.get("p90_views", 0) or 0

    sh_views = sorted([v["view_count"] for v in shorts]) if shorts else []
    sh_avg = round(sum(sh_views) / len(sh_views)) if sh_views else 0
    sh_p10 = sh_views[max(0, int(len(sh_views) * 0.10) - 1)] if sh_views else 0
    sh_p50 = sh_views[max(0, int(len(sh_views) * 0.50) - 1)] if sh_views else 0
    sh_p90 = sh_views[min(len(sh_views) - 1, int(len(sh_views) * 0.90))] if sh_views else 0

    def lf_rev(views): return round((views / 1000) * cpm * lf_per_month, 2)
    def sh_rev(views): return round((views / 1000) * SHORTS_CPM * sh_per_month, 2)

    return {
        "niche_detected": niche,
        "disclaimer": "AdSense-only estimate. Excludes brand deals, merch, and other revenue streams.",
        "long_form": {
            "cpm_usd": cpm,
            "videos_per_month_est": lf_per_month,
            "avg_views": lf_avg,
            "monthly_revenue_p10_usd": lf_rev(lf_p10),
            "monthly_revenue_p50_usd": lf_rev(lf_p50),
            "monthly_revenue_p90_usd": lf_rev(lf_p90),
            "monthly_revenue_avg_usd": lf_rev(lf_avg),
        },
        "shorts": {
            "cpm_usd": SHORTS_CPM,
            "videos_per_month_est": sh_per_month,
            "avg_views": sh_avg,
            "monthly_revenue_p10_usd": sh_rev(sh_p10),
            "monthly_revenue_p50_usd": sh_rev(sh_p50),
            "monthly_revenue_p90_usd": sh_rev(sh_p90),
            "monthly_revenue_avg_usd": sh_rev(sh_avg),
        },
        "combined": {
            "monthly_revenue_p10_usd": round(lf_rev(lf_p10) + sh_rev(sh_p10), 2),
            "monthly_revenue_p50_usd": round(lf_rev(lf_p50) + sh_rev(sh_p50), 2),
            "monthly_revenue_p90_usd": round(lf_rev(lf_p90) + sh_rev(sh_p90), 2),
            "monthly_revenue_avg_usd": round(lf_rev(lf_avg) + sh_rev(sh_avg), 2),
        },
    }


def _detect_niche(text: str) -> str:
    if any(w in text for w in ["challenge", "viral", "stunt", "squid game", "beast games", "feastables"]):
        return "entertainment"
    if any(w in text for w in ["finance", "investing", "stock", "crypto"]):
        return "finance"
    if any(w in text for w in ["gaming", "game", "esports"]):
        return "gaming"
    if any(w in text for w in ["education", "tutorial", "learn", "course", "study"]):
        return "education"
    if any(w in text for w in ["health", "fitness", "wellness", "medical"]):
        return "health"
    if any(w in text for w in ["business", "entrepreneur", "startup", "marketing"]):
        return "business"
    if any(w in text for w in ["tech", "software", "coding", "programming", "saas"]):
        return "tech"
    if any(w in text for w in ["beauty", "makeup", "fashion", "style"]):
        return "beauty"
    if any(w in text for w in ["food", "cooking", "recipe"]):
        return "food"
    if any(w in text for w in ["travel", "vlog"]):
        return "travel"
    return "general"
