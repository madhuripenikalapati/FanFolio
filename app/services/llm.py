import json
import re
from datetime import datetime, timedelta, timezone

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


# ─── AI Underwriting Report ─────────────────────────────────────────────────

UNDERWRITING_SYSTEM_PROMPT = """You are FanFolio's AI Underwriting Analyst. Generate investor-grade analysis content for content creators.
Be analytical, transparent, and use professional language suitable for both creators and retail investors.
Never hide negative data. Always be balanced and honest.
Always respond in valid JSON only — no markdown, no explanation outside the JSON."""


async def generate_underwriting_report(
    creator_name: str,
    all_signals: dict,
    llm_result: dict,
    revenue_proxy: dict,
    forecast: dict,
    upcoming_video: dict | None = None,
) -> dict:
    """Build the complete AI Underwriting Report from all computed signals."""
    youtube = all_signals.get("youtube", {})
    instagram = all_signals.get("instagram", {}) or {}
    social = all_signals.get("social", {}) or {}
    channel = youtube.get("channel", {})
    metrics = youtube.get("metrics", {})
    scores = llm_result.get("scores", {})

    subs = channel.get("subscriber_count", 0) or 0
    total_views = channel.get("total_views", 0) or 0
    total_videos = channel.get("video_count", 0) or 0
    avg_views = metrics.get("avg_views", 0) or 0
    upload_cadence = metrics.get("upload_cadence_days") or 7
    growth_pct = metrics.get("growth_signal_pct", 0) or 0

    uploads_per_month = max(1, round(30 / max(1, upload_cadence)))
    monthly_views_est = round(avg_views * uploads_per_month)

    view_forecast = _compute_view_forecast(monthly_views_est, growth_pct)

    combined = (revenue_proxy or {}).get("combined", {})
    monthly_revenue_avg = combined.get("monthly_revenue_avg_usd", 0) or 0
    rpm_est = (monthly_revenue_avg / monthly_views_est * 1000) if monthly_views_est > 0 else 0.0
    revenue_scenarios = _compute_revenue_scenarios(view_forecast, rpm_est, monthly_revenue_avg)

    risk_factors = _compute_risk_factors(scores, metrics, instagram, social, revenue_proxy or {})

    overall = scores.get("overall", 0) or 0
    confidence_score = _compute_confidence_score(all_signals, metrics, llm_result)
    data_points = _estimate_data_points(all_signals)

    try:
        text = await _llm_generate_report_text(
            creator_name, all_signals, llm_result, revenue_proxy, upcoming_video
        )
        if not text or "error" in text:
            text = _rules_report_text(creator_name, all_signals, llm_result, revenue_proxy)
    except Exception:
        text = _rules_report_text(creator_name, all_signals, llm_result, revenue_proxy)

    recent_videos = youtube.get("recent_videos", [])
    recent_90d = sum(1 for v in recent_videos if _within_days(v.get("published_at"), 90))

    ig_followers = instagram.get("follower_count", 0) or 0
    ig_er = instagram.get("engagement_rate_pct", 0) or 0
    ig_handle = instagram.get("username", "") or ""

    tw_data = (social.get("twitter") or {})
    tw_followers = tw_data.get("followers_count", 0) or 0

    li_data = (social.get("linkedin") or {})
    li_followers = li_data.get("followers_count", 0) or 0

    tt_data = (social.get("tiktok") or {})
    tt_followers = tt_data.get("followers_count", 0) or 0

    controversy_list = llm_result.get("controversy_signals", []) or []
    has_controversy = bool(controversy_list)

    return {
        "channel_overview": {
            "name": creator_name,
            "handle": channel.get("handle", ""),
            "country": channel.get("country", ""),
            "niche_tags": text.get("niche_tags", [_detect_niche_label(revenue_proxy)]),
            "subscribers": subs,
            "avg_views": avg_views,
            "total_views": total_views,
            "total_videos": total_videos,
            "growth_30d_pct": growth_pct,
            "views_last_30d": monthly_views_est,
            "score": overall,
            "score_label": _score_label(overall),
            "thumbnail_url": channel.get("thumbnail_url"),
        },
        "youtube_signals": {
            "subscribers": subs,
            "total_views": total_views,
            "recent_videos_90d": recent_90d,
            "growth_30d_pct": growth_pct,
            "cadence_description": text.get("cadence_description", _rules_cadence_description(metrics)),
            "notes": text.get("channel_notes", []),
        },
        "social_signals": {
            "instagram": {
                "followers": ig_followers,
                "engagement_rate_pct": ig_er,
                "handle": ig_handle,
            } if ig_followers else None,
            "twitter": {"followers": tw_followers} if tw_followers else None,
            "linkedin": {"followers": li_followers} if li_followers else None,
            "tiktok": {"followers": tt_followers} if tt_followers else None,
            "no_controversy": not has_controversy,
            "summary": text.get("social_summary", ""),
        },
        "trending_topics": text.get("trending_topics", []),
        "trending_note": text.get("trending_note", ""),
        "view_forecast": view_forecast,
        "revenue_scenarios": revenue_scenarios,
        "risk_factors": risk_factors,
        "ai_assessment": {
            "strengths": text.get("strengths", llm_result.get("bullish_signals", [])),
            "watch_factors": text.get("watch_factors", llm_result.get("risk_flags", [])),
        },
        "investment_summary": {
            "score": overall,
            "score_label": _score_label(overall),
            "risk_level": _investment_risk_level(overall, risk_factors),
            "verdict": text.get("investment_verdict", llm_result.get("narrative") or ""),
            "recommendation": _investment_recommendation(overall),
        },
        "upcoming_video_analysis": (
            _upcoming_video_analysis(upcoming_video, metrics, revenue_proxy)
            if upcoming_video else None
        ),
        "confidence_score": confidence_score,
        "data_points_analyzed": data_points,
        "generated_at": datetime.now(timezone.utc).date().isoformat(),
        "disclaimer": (
            "This is an AI-generated forecast based on available data. "
            "Past performance is not indicative of future results."
        ),
    }


async def _llm_generate_report_text(
    creator_name: str,
    all_signals: dict,
    llm_result: dict,
    revenue_proxy: dict,
    upcoming_video: dict | None,
) -> dict:
    """LLM call that generates all human-readable text sections of the report."""
    youtube = all_signals.get("youtube", {})
    recent_titles = [
        v.get("title") for v in youtube.get("recent_videos", [])[:12] if v.get("title")
    ]
    payload = {
        "channel": youtube.get("channel", {}),
        "metrics": youtube.get("metrics", {}),
        "recent_video_titles": recent_titles,
        "instagram": all_signals.get("instagram", {}),
        "social": all_signals.get("social", {}),
        "trends": all_signals.get("google_trends", {}),
        "scores": llm_result.get("scores", {}),
        "niche": (revenue_proxy or {}).get("niche_detected"),
        "existing_bullish": llm_result.get("bullish_signals", []),
        "existing_risks": llm_result.get("risk_flags", []),
        "existing_narrative": llm_result.get("narrative", ""),
    }

    prompt = f"""Generate investor-grade underwriting report content for creator: {creator_name}

Data summary:
{json.dumps(payload, default=str)[:8000]}

Upcoming video: {json.dumps(upcoming_video) if upcoming_video else "Not provided"}

Return exactly this JSON structure (no extra fields):
{{
  "niche_tags": ["tag1", "tag2", "tag3"],
  "trending_topics": [
    {{"topic": "string"}},
    {{"topic": "string"}},
    {{"topic": "string"}},
    {{"topic": "string"}},
    {{"topic": "string"}}
  ],
  "trending_note": "1-2 sentence explanation of overall trend alignment strength",
  "social_summary": "1 sentence summary of social signal quality and risk implication",
  "cadence_description": "Human-readable upload schedule (e.g. Consistent 1-2 long-form videos/week + AI-assisted shorts)",
  "channel_notes": ["notable operational note if applicable, else empty array"],
  "strengths": [
    "Investor-grade strength bullet 1",
    "Investor-grade strength bullet 2",
    "Investor-grade strength bullet 3"
  ],
  "watch_factors": [
    "Investor-grade risk bullet 1",
    "Investor-grade risk bullet 2"
  ],
  "investment_verdict": "2-3 sentence investment thesis for potential investors"
}}"""

    response = await _llm_client.chat.completions.create(
        model=settings.groq_model,
        messages=[
            {"role": "system", "content": UNDERWRITING_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        temperature=0.3,
    )
    raw = response.choices[0].message.content
    raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
    raw = re.sub(r"\s*```$", "", raw.strip())
    return json.loads(raw)


def _rules_report_text(
    creator_name: str,
    all_signals: dict,
    llm_result: dict,
    revenue_proxy: dict,
) -> dict:
    """Rules-based fallback for all human-readable report text sections."""
    metrics = (all_signals.get("youtube") or {}).get("metrics", {})
    return {
        "niche_tags": [_detect_niche_label(revenue_proxy)],
        "trending_topics": [],
        "trending_note": "Trend alignment data unavailable for this analysis.",
        "social_summary": "Social presence detected; manual review recommended.",
        "cadence_description": _rules_cadence_description(metrics),
        "channel_notes": [],
        "strengths": llm_result.get("bullish_signals", []) or [
            "Channel data collected — review detailed metrics for investment signals."
        ],
        "watch_factors": llm_result.get("risk_flags", []) or [
            "Review all signals carefully before making any investment decision."
        ],
        "investment_verdict": llm_result.get("narrative") or (
            f"{creator_name} is under analysis. Review metrics and scores for investment suitability."
        ),
    }


# ─── Computational helpers ───────────────────────────────────────────────────

def _compute_view_forecast(monthly_views: int, growth_pct: float) -> dict:
    """Project 30d / 90d / 180d views at Conservative / Base / Optimistic levels."""
    base = max(100, monthly_views)
    adj_factor = 1 + max(-0.25, min(0.25, (growth_pct / 100) * 0.5))
    adjusted = round(base * adj_factor)
    return {
        "30d": {
            "conservative": round(adjusted * 0.80),
            "base": adjusted,
            "optimistic": round(adjusted * 1.50),
        },
        "90d": {
            "conservative": round(adjusted * 0.80 * 3),
            "base": round(adjusted * 3),
            "optimistic": round(adjusted * 1.50 * 3),
        },
        "180d": {
            "conservative": round(adjusted * 0.80 * 6),
            "base": round(adjusted * 6),
            "optimistic": round(adjusted * 1.50 * 6),
        },
    }


def _compute_revenue_scenarios(
    view_forecast: dict, rpm_est: float, monthly_revenue_avg: float
) -> dict:
    """Compute 180-day revenue at Conservative / Base / Optimistic view levels."""
    rpm = max(0.01, rpm_est)

    def rev(views: int) -> int:
        return max(0, round(views / 1000 * rpm))

    vf = view_forecast["180d"]
    return {
        "est_monthly_usd": round(monthly_revenue_avg),
        "platform_label": "YouTube AdSense only",
        "180d": {
            "conservative": {
                "views": vf["conservative"],
                "revenue_usd": rev(vf["conservative"]),
            },
            "base": {
                "views": vf["base"],
                "revenue_usd": rev(vf["base"]),
            },
            "optimistic": {
                "views": vf["optimistic"],
                "revenue_usd": rev(vf["optimistic"]),
            },
        },
        "forecast_notes": {
            "conservative": "Assumes -20% below trend (algorithm shift or content fatigue)",
            "base": "Trend-line forecast. Current cadence maintained.",
            "optimistic": "+50% above trend from viral breakout or major collaboration",
        },
    }


def _compute_risk_factors(
    scores: dict,
    metrics: dict,
    instagram: dict,
    social: dict,
    revenue_proxy: dict,
) -> dict:
    """Compute the five investor-facing risk factor scores (0–100)."""
    growth_trend = int(scores.get("growth", 50))
    cadence_reliability = int(scores.get("consistency", 50))

    # Platform diversification
    platform_div = 50
    ig_f = (instagram or {}).get("follower_count", 0) or 0
    if ig_f > 500_000:
        platform_div += 20
    elif ig_f > 100_000:
        platform_div += 12
    elif ig_f > 10_000:
        platform_div += 6

    social = social or {}
    tw_f = (social.get("twitter") or {}).get("followers_count", 0) or 0
    if tw_f > 100_000:
        platform_div += 12
    elif tw_f > 10_000:
        platform_div += 6

    li_f = (social.get("linkedin") or {}).get("followers_count", 0) or 0
    if li_f > 10_000:
        platform_div += 8
    elif li_f > 1_000:
        platform_div += 4

    # Low volatility — based on P10/P90 spread relative to avg
    avg = metrics.get("avg_views", 1) or 1
    p10 = metrics.get("p10_views", 0) or 0
    p90 = metrics.get("p90_views", 0) or 0
    spread = (p90 - p10) / max(1, avg)
    if spread < 0.5:
        low_volatility = 90
    elif spread < 1.0:
        low_volatility = 82
    elif spread < 2.0:
        low_volatility = 72
    elif spread < 3.5:
        low_volatility = 60
    elif spread < 5.0:
        low_volatility = 50
    else:
        low_volatility = 35

    # Low concentration risk — proxy via monetization score
    monetization = int(scores.get("monetization", 40))
    low_concentration = min(95, max(20, 30 + round(monetization * 0.52)))

    return {
        "growth_trend": min(100, max(0, growth_trend)),
        "cadence_reliability": min(100, max(0, cadence_reliability)),
        "platform_diversification": min(100, max(0, platform_div)),
        "low_volatility": min(100, max(0, low_volatility)),
        "low_concentration_risk": min(100, max(0, low_concentration)),
    }


def _score_label(score: int) -> str:
    if score >= 90:
        return "Exceptional"
    if score >= 80:
        return "Strong"
    if score >= 70:
        return "Good"
    if score >= 60:
        return "Moderate"
    if score >= 50:
        return "Below Average"
    return "Weak"


def _compute_confidence_score(
    all_signals: dict, metrics: dict, llm_result: dict
) -> int:
    """Score data quality / completeness on 0–100."""
    score = 30  # baseline

    yt = all_signals.get("youtube", {}) or {}
    if yt.get("channel") and not yt.get("error"):
        score += 20

    videos_n = metrics.get("videos_analyzed", 0) or 0
    if videos_n >= 20:
        score += 10
    elif videos_n >= 10:
        score += 5

    ig = all_signals.get("instagram", {}) or {}
    if ig and not ig.get("error") and ig.get("follower_count"):
        score += 10

    soc = all_signals.get("social", {}) or {}
    if soc and not soc.get("error"):
        score += 5

    trends = all_signals.get("google_trends", {}) or {}
    if trends and not trends.get("error"):
        score += 5

    news = all_signals.get("news", {}) or {}
    if news and not news.get("error"):
        score += 5

    if llm_result.get("synthesis_method") == "llm":
        score += 10

    if not any(
        isinstance(v, dict) and v.get("error")
        for v in all_signals.values()
    ):
        score += 5

    return min(100, score)


def _estimate_data_points(all_signals: dict) -> int:
    """Rough count of discrete data items processed."""
    points = 0
    yt = all_signals.get("youtube", {}) or {}
    if yt.get("channel"):
        points += 50
    points += len(yt.get("recent_videos", [])) * 8

    ig = all_signals.get("instagram", {}) or {}
    if ig.get("follower_count"):
        points += 200
    points += len(ig.get("recent_posts", [])) * 5

    soc = all_signals.get("social", {}) or {}
    if soc and not soc.get("error"):
        points += 300

    trends = all_signals.get("google_trends", {}) or {}
    if trends and not trends.get("error"):
        points += 100

    news = all_signals.get("news", {}) or {}
    points += len((news.get("articles") or [])) * 10

    return max(100, points)


def _within_days(published_at_str: str | None, days: int) -> bool:
    if not published_at_str:
        return False
    try:
        published = datetime.fromisoformat(published_at_str.replace("Z", "+00:00"))
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        return published >= cutoff
    except Exception:
        return False


def _detect_niche_label(revenue_proxy: dict) -> str:
    niche_map = {
        "finance": "Finance & Investing",
        "business": "Business & Entrepreneurship",
        "tech": "Technology & AI",
        "education": "Education",
        "health": "Health & Wellness",
        "gaming": "Gaming",
        "entertainment": "Entertainment",
        "beauty": "Beauty & Fashion",
        "food": "Food & Cooking",
        "travel": "Travel & Lifestyle",
        "general": "General",
    }
    niche = (revenue_proxy or {}).get("niche_detected", "general")
    return niche_map.get(niche, "General")


def _rules_cadence_description(metrics: dict) -> str:
    cadence = metrics.get("upload_cadence_days") or 7
    lf = metrics.get("long_form_count", 0) or 0
    sh = metrics.get("shorts_count", 0) or 0

    if cadence <= 2:
        freq = "daily"
    elif cadence <= 4:
        freq = "2–3 times/week"
    elif cadence <= 7:
        freq = "weekly"
    elif cadence <= 14:
        freq = "bi-weekly"
    else:
        freq = f"approximately every {round(cadence)} days"

    if sh > lf:
        return f"Primarily Shorts with occasional long-form content (~{freq})"
    if sh > 0:
        return f"Long-form videos ~{freq} + Shorts"
    return f"Long-form content ~{freq}"


def _investment_risk_level(score: int, risk_factors: dict) -> str:
    avg_risk = sum(risk_factors.values()) / max(1, len(risk_factors))
    if score >= 80 and avg_risk >= 75:
        return "Low Risk"
    if score >= 65 and avg_risk >= 60:
        return "Medium Risk"
    return "High Risk"


def _investment_recommendation(score: int) -> str:
    if score >= 85:
        return (
            "Suitable for moderate to low risk investors. "
            "Strong channel fundamentals support a long-term investment thesis."
        )
    if score >= 70:
        return (
            "Suitable for investors with moderate risk tolerance. "
            "Monitor growth trends and upload cadence closely."
        )
    if score >= 55:
        return (
            "Higher-risk investment. Suitable only for investors with high risk appetite "
            "and well-diversified portfolios."
        )
    return (
        "Not recommended for investment at this time. "
        "Significant risk factors are present — conduct thorough due diligence."
    )


def _upcoming_video_analysis(
    upcoming_video: dict, metrics: dict, revenue_proxy: dict
) -> dict:
    """Produce a per-video view & revenue projection for the upcoming video."""
    avg_views = metrics.get("avg_views", 0) or 0
    p50 = metrics.get("p50_views", 0) or 0
    p90 = metrics.get("p90_views", 0) or 0
    cpm = (revenue_proxy or {}).get("long_form", {}).get("cpm_usd", 2.5)

    def rev(views: int) -> int:
        return max(0, round(views / 1000 * cpm * 0.55))  # ~55% creator share

    return {
        "title": upcoming_video.get("title", ""),
        "description": upcoming_video.get("description", ""),
        "format": upcoming_video.get("format", ""),
        "planned_date": upcoming_video.get("publish_date", ""),
        "projected_views": {
            "conservative": round(avg_views * 0.70),
            "base": p50,
            "optimistic": p90,
        },
        "projected_revenue_usd": {
            "conservative": rev(round(avg_views * 0.70)),
            "base": rev(p50),
            "optimistic": rev(p90),
        },
    }
