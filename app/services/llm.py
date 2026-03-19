import json
import re

from openai import AsyncOpenAI

from app.core.config import settings

# LLM client — Groq (primary), OpenAI-compatible
_llm_client = AsyncOpenAI(
    api_key=settings.groq_api_key,
    base_url="https://api.groq.com/openai/v1",
)

SYSTEM_PROMPT = """You are FanFolio's AI underwriter. You analyze content creators as investment opportunities.
Given raw signals from multiple data sources, you must:
1. Detect life events (marriage, baby, health, burnout, milestones, etc.)
2. Assess controversies — determine if they are bullish (drove audience growth) or bearish (reputational damage)
3. Evaluate monetization maturity
4. Assess platform risk
5. Generate a concise investment thesis

Be nuanced. Controversy is not always bad. A creator bouncing back from drama often has a more loyal fanbase.
Always respond in valid JSON only — no markdown, no explanation outside the JSON."""


async def synthesize(creator_name: str, all_signals: dict) -> dict:
    """
    Try LLM synthesis first; fall back to rules-based scoring if unavailable.
    """
    try:
        result = await _llm_synthesize(creator_name, all_signals)
        if result and "error" not in result:
            return result
    except Exception:
        pass

    # Fallback: rules-based scoring
    return _rules_synthesize(creator_name, all_signals)


async def _llm_synthesize(creator_name: str, all_signals: dict) -> dict:
    prompt = f"""Analyze this content creator: {creator_name}

Here are all collected signals:
{json.dumps(all_signals, indent=2, default=str)[:12000]}

Return a JSON object with this exact structure:
{{
  "life_events": [
    {{"event": "string", "detected_from": "string", "date_approx": "string", "impact": "positive|negative|neutral"}}
  ],
  "controversy_signals": [
    {{"description": "string", "source": "string", "rating": "bullish|bearish|neutral", "reasoning": "string"}}
  ],
  "scores": {{
    "growth": 0,
    "engagement": 0,
    "monetization": 0,
    "consistency": 0,
    "trend_alignment": 0,
    "platform_risk": 0,
    "overall": 0
  }},
  "forecast_adjustment": {{
    "p10_multiplier": 1.0,
    "p50_multiplier": 1.0,
    "p90_multiplier": 1.0,
    "reasoning": "string"
  }},
  "risk_flags": ["string"],
  "bullish_signals": ["string"],
  "narrative": "2-3 paragraph investment thesis for this creator"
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

    # Strip markdown code fences if present
    raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
    raw = re.sub(r"\s*```$", "", raw.strip())

    result = json.loads(raw)

    # Normalize scores to 0-100 int (LLMs sometimes return 0-1 floats)
    if "scores" in result:
        for k, v in result["scores"].items():
            if isinstance(v, float) and v <= 1.0:
                result["scores"][k] = round(v * 100)
            else:
                result["scores"][k] = int(v)

    result["synthesis_method"] = "llm"
    return result


def _rules_synthesize(creator_name: str, all_signals: dict) -> dict:
    """
    Fully rules-based fallback — computes all scores from raw signal data.
    No LLM required. Always works.
    """
    youtube = all_signals.get("youtube", {})
    trends = all_signals.get("google_trends", {})
    news = all_signals.get("news", {})
    instagram = all_signals.get("instagram", {})
    social = all_signals.get("social", {})

    metrics = youtube.get("metrics", {})
    channel = youtube.get("channel", {})

    # --- Growth score (0-100) ---
    growth_score = 50
    view_growth = metrics.get("growth_signal_pct", 0) or 0
    if view_growth > 20:
        growth_score = 90
    elif view_growth > 10:
        growth_score = 75
    elif view_growth > 0:
        growth_score = 60
    elif view_growth < -10:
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
    trend_score = 50
    trend_value = trends.get("current_interest", 0) or 0
    if trend_value > 75:
        trend_score = 90
    elif trend_value > 50:
        trend_score = 70
    elif trend_value > 25:
        trend_score = 55
    elif trend_value == 0:
        trend_score = 40

    # --- Monetization score (0-100) ---
    monetization_score = 50
    description = (channel.get("description") or "").lower()
    keywords = (channel.get("keywords") or "").lower()
    combined = description + " " + keywords
    monetization_signals = ["merch", "feastables", "course", "patreon", "sponsor",
                            "brand", "shop", "store", "membership", "affiliate",
                            "viewstats", "lunchly", "beast games", "snack", "software company"]
    hit_count = sum(1 for w in monetization_signals if w in combined)
    monetization_score = min(95, 40 + hit_count * 10)

    # Check Instagram ER as bonus
    ig_er = instagram.get("engagement_rate_pct", 0) or 0
    if ig_er > 3:
        monetization_score = min(95, monetization_score + 10)

    # --- Platform risk score (0-100, lower = more risky) ---
    platform_risk = 70  # default moderate-safe
    subs = channel.get("subscriber_count", 0) or 0
    if subs > 10_000_000:
        platform_risk = 85  # large channels rarely demonetized
    elif subs < 100_000:
        platform_risk = 50

    # --- Overall (weighted average) ---
    overall = round(
        growth_score * 0.25
        + engagement_score * 0.20
        + consistency_score * 0.15
        + monetization_score * 0.20
        + trend_score * 0.10
        + platform_risk * 0.10
    )

    # --- Life events: scan recent video titles ---
    life_events = []
    life_keywords = {
        "marriage": ["married", "wedding", "engaged", "engagement", "proposal"],
        "baby": ["baby", "pregnant", "pregnancy", "expecting", "newborn"],
        "health": ["surgery", "hospital", "sick", "cancer", "recovery", "health"],
        "burnout": ["break", "burnout", "quit", "leaving", "mental health"],
        "milestone": ["million", "subscribers", "anniversary", "years"],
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
    for article in news.get("articles", []):
        headline = (article.get("title") or "").lower()
        if any(kw in headline for kw in controversy_kws):
            controversy_signals.append({
                "description": article.get("title"),
                "source": article.get("source"),
                "rating": "neutral",
                "reasoning": "Detected via news headline — manual review recommended",
            })

    # --- Bullish/risk flags ---
    bullish = []
    risk_flags = []

    if view_growth > 10:
        bullish.append(f"Strong view growth (recent vs older): +{view_growth:.1f}%")
    if er > 5:
        bullish.append(f"High engagement rate: {er:.1f}%")
    if hit_count >= 3:
        bullish.append("Strong monetization diversification detected")
    if trend_value > 60:
        bullish.append(f"Currently trending on Google (score: {trend_value})")
    if ig_er > 3:
        bullish.append(f"Strong Instagram engagement: {ig_er:.1f}%")

    if cadence > 21:
        risk_flags.append(f"Slow upload cadence: every {cadence:.0f} days")
    if view_growth < -10:
        risk_flags.append(f"View decline detected: {view_growth:.1f}% recent vs older videos")
    if controversy_signals:
        risk_flags.append(f"{len(controversy_signals)} controversy mention(s) in news")

    # --- Narrative ---
    avg_views = metrics.get("avg_views", 0) or 0
    subs_fmt = f"{subs / 1_000_000:.1f}M" if subs >= 1_000_000 else f"{subs:,}"
    narrative = (
        f"{creator_name} is a content creator with {subs_fmt} subscribers and an average of "
        f"{avg_views:,.0f} views per video. "
        f"Engagement rate stands at {er:.1f}%, with uploads every {cadence:.0f} days on average. "
        f"Growth momentum is {'strong' if growth_score >= 70 else 'moderate' if growth_score >= 50 else 'weak'}. "
        f"Monetization signals score {monetization_score}/100, suggesting "
        f"{'mature' if monetization_score >= 70 else 'developing'} revenue diversification. "
        f"Overall investability score: {overall}/100."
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
            "reasoning": "Rules-based — no LLM adjustment applied",
        },
        "risk_flags": risk_flags,
        "bullish_signals": bullish,
        "narrative": narrative,
        "synthesis_method": "rules_based",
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

    # Split recent videos into long-form and Shorts
    long_form = [v for v in videos if not v.get("is_short")]
    shorts = [v for v in videos if v.get("is_short")]

    # Estimate monthly upload split based on observed ratio
    total_observed = max(1, len(long_form) + len(shorts))
    total_cadence = metrics.get("upload_cadence_days") or 7
    total_per_month = max(1, round(30 / total_cadence))
    lf_per_month = max(0, round(total_per_month * len(long_form) / total_observed))
    sh_per_month = max(0, round(total_per_month * len(shorts) / total_observed))

    # Long-form metrics (already Shorts-excluded from collector)
    lf_avg = metrics.get("avg_views", 0) or 0
    lf_p10 = metrics.get("p10_views", 0) or 0
    lf_p50 = metrics.get("p50_views", 0) or 0
    lf_p90 = metrics.get("p90_views", 0) or 0

    # Shorts metrics from raw video list
    sh_views = sorted([v["view_count"] for v in shorts]) if shorts else []
    sh_avg = round(sum(sh_views) / len(sh_views)) if sh_views else 0
    sh_p10 = sh_views[max(0, int(len(sh_views) * 0.10) - 1)] if sh_views else 0
    sh_p50 = sh_views[max(0, int(len(sh_views) * 0.50) - 1)] if sh_views else 0
    sh_p90 = sh_views[min(len(sh_views) - 1, int(len(sh_views) * 0.90))] if sh_views else 0

    def lf_rev(views): return round((views / 1000) * cpm * lf_per_month, 2)
    def sh_rev(views): return round((views / 1000) * SHORTS_CPM * sh_per_month, 2)

    return {
        "niche_detected": niche,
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
    # Entertainment/challenge checked first — broad creators like MrBeast hit "software" etc.
    if any(w in text for w in ["challenge", "stunt", "viral", "squid game", "beast games", "feastables"]):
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
