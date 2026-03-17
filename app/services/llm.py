import json

from openai import AsyncOpenAI

from app.core.config import settings

client = AsyncOpenAI(api_key=settings.openai_api_key)

SYSTEM_PROMPT = """You are FanFolio's AI underwriter. You analyze content creators as investment opportunities.
Given raw signals from multiple data sources, you must:
1. Detect life events (marriage, baby, health, burnout, milestones, etc.)
2. Assess controversies — determine if they are bullish (drove audience growth) or bearish (reputational damage)
3. Evaluate monetization maturity
4. Assess platform risk
5. Generate a concise investment thesis

Be nuanced. Controversy is not always bad. A creator bouncing back from drama often has a more loyal fanbase.
Always respond in valid JSON."""


async def synthesize(creator_name: str, all_signals: dict) -> dict:
    """
    Feed all collected signals to OpenAI and get back:
    - life_events detected
    - controversy signals with bullish/bearish rating
    - per-category scores
    - overall investability score
    - P10/P50/P90 forecast adjustment
    - narrative investment thesis
    """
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
    "growth": 0-100,
    "engagement": 0-100,
    "monetization": 0-100,
    "consistency": 0-100,
    "trend_alignment": 0-100,
    "platform_risk": 0-100,
    "overall": 0-100
  }},
  "forecast_adjustment": {{
    "p10_multiplier": float,
    "p50_multiplier": float,
    "p90_multiplier": float,
    "reasoning": "string"
  }},
  "risk_flags": ["string"],
  "bullish_signals": ["string"],
  "narrative": "2-3 paragraph investment thesis for this creator"
}}"""

    try:
        response = await client.chat.completions.create(
            model=settings.openai_model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.3,
        )
        return json.loads(response.choices[0].message.content)
    except Exception as e:
        return {"error": str(e)}


def compute_revenue_proxy(youtube_data: dict, scores: dict) -> dict:
    """
    Estimate monthly revenue proxy based on views and niche CPM.
    CPM ranges are hardcoded by niche keyword detection (no external API needed).
    """
    channel = youtube_data.get("channel", {})
    metrics = youtube_data.get("metrics", {})

    keywords = (channel.get("keywords") or "").lower()
    description = (channel.get("description") or "").lower()
    combined = keywords + " " + description

    # CPM lookup by niche (USD per 1000 views)
    cpm = 2.0  # default
    if any(w in combined for w in ["finance", "investing", "stock", "crypto", "money"]):
        cpm = 12.0
    elif any(w in combined for w in ["tech", "software", "coding", "programming", "saas"]):
        cpm = 8.0
    elif any(w in combined for w in ["education", "tutorial", "learn", "course", "study"]):
        cpm = 6.0
    elif any(w in combined for w in ["health", "fitness", "wellness", "medical"]):
        cpm = 5.0
    elif any(w in combined for w in ["business", "entrepreneur", "startup", "marketing"]):
        cpm = 9.0
    elif any(w in combined for w in ["gaming", "game", "esports"]):
        cpm = 3.0
    elif any(w in combined for w in ["beauty", "makeup", "fashion", "style"]):
        cpm = 4.0
    elif any(w in combined for w in ["food", "cooking", "recipe"]):
        cpm = 3.5
    elif any(w in combined for w in ["travel", "vlog"]):
        cpm = 3.0

    avg_views = metrics.get("avg_views", 0)
    p10 = metrics.get("p10_views", 0)
    p50 = metrics.get("p50_views", 0)
    p90 = metrics.get("p90_views", 0)

    # Assume ~4 videos/month (adjust by cadence later)
    videos_per_month = 4
    if metrics.get("upload_cadence_days"):
        cadence = metrics["upload_cadence_days"]
        videos_per_month = max(1, round(30 / cadence))

    def rev(views): return round((views / 1000) * cpm * videos_per_month, 2)

    return {
        "estimated_cpm_usd": cpm,
        "niche_detected": _detect_niche(combined),
        "videos_per_month_est": videos_per_month,
        "monthly_revenue_p10_usd": rev(p10),
        "monthly_revenue_p50_usd": rev(p50),
        "monthly_revenue_p90_usd": rev(p90),
        "monthly_revenue_avg_usd": rev(avg_views),
    }


def _detect_niche(text: str) -> str:
    if any(w in text for w in ["finance", "investing", "stock", "crypto"]):
        return "finance"
    if any(w in text for w in ["tech", "software", "coding", "programming"]):
        return "tech"
    if any(w in text for w in ["education", "tutorial", "learn", "course"]):
        return "education"
    if any(w in text for w in ["health", "fitness", "wellness"]):
        return "health"
    if any(w in text for w in ["business", "entrepreneur", "startup"]):
        return "business"
    if any(w in text for w in ["gaming", "game", "esports"]):
        return "gaming"
    if any(w in text for w in ["beauty", "makeup", "fashion"]):
        return "beauty"
    if any(w in text for w in ["food", "cooking", "recipe"]):
        return "food"
    if any(w in text for w in ["travel", "vlog"]):
        return "travel"
    return "general"
