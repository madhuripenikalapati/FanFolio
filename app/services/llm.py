import json
import re

import anthropic
from openai import AsyncOpenAI

from app.core.config import settings

# Claude (primary)
_claude_client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)

# Groq (fallback)
_groq_client = AsyncOpenAI(
    api_key=settings.groq_api_key,
    base_url="https://api.groq.com/openai/v1",
)

SYSTEM_PROMPT = """You are FanFolio's AI underwriter. You analyze content creators as AdSense investment opportunities.
Revenue model: YouTube AdSense only (CPM × views). No brand deals, sponsorships, or merchandise.

You will receive real-time measured signals from our data pipeline. These are factual ground truth — treat them as authoritative:
- YouTube metrics (views, engagement, cadence, P10/P50/P90) are live API data
- Google Trends scores are current
- News articles are recent press coverage
- Social metrics are live where available

YOUR JOB: Use these measured signals as your factual foundation, then apply your own knowledge to enrich the analysis:
- If you know this creator — their content style, audience demographics, brand positioning, past controversies, niche reputation — use that knowledge
- If you know their topic space — AI, tech, finance, gaming, etc. — apply your understanding of CPM trends, advertiser demand, competitive saturation
- If you know their country/market — apply realistic CPM adjustments (India vs US vs UK audiences have very different RPMs)
- If measured data is missing for a platform, use your knowledge of the creator's presence there if you have it
- Cross-reference titles and descriptions against your knowledge: a video titled "Kata series" means something specific if you know the creator

The measured data anchors your analysis to reality. Your knowledge makes it insightful.

Scoring philosophy (0-100):
- growth: trajectory from measured view data + your knowledge of channel momentum
- engagement: measured likes/views ratio + your assessment of audience quality
- monetization: AdSense CPM by niche (finance $12 > business $9 > tech $8 > education $6 > general $2.50), long-form ratio, advertiser safety — apply country CPM discount if creator is from low-RPM market (India, SE Asia, etc.)
- consistency: measured cadence regularity
- trend_alignment: Google Trends data + your knowledge of topic demand
- platform_risk: demonetization exposure from content + single-platform dependency
- volatility: tight P10/P90 spread = predictable = HIGH score. Wide spread = episodic = LOW score
- concentration_risk: narrow topic dependency = LOW score. Diversified = HIGH score
- platform_diversification: measured active platforms + your knowledge of their social presence
- overall: weighted synthesis

Always respond in valid JSON only — no markdown, no explanation outside the JSON."""


async def synthesize(creator_name: str, all_signals: dict) -> dict:
    """
    Try Claude first, then Groq, then rules-based fallback.
    """
    if settings.anthropic_api_key:
        try:
            result = await _claude_synthesize(creator_name, all_signals)
            if result and "error" not in result:
                return result
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning(f"Claude synthesis failed: {type(e).__name__}: {e}")

    if settings.groq_api_key:
        try:
            result = await _llm_synthesize(creator_name, all_signals)
            if result and "error" not in result:
                return result
        except Exception:
            pass

    return _rules_synthesize(creator_name, all_signals)


def _build_signal_summary(creator_name: str, all_signals: dict) -> str:
    """
    Compress all raw signals into a compact, LLM-friendly summary.
    Failed/missing sources are omitted entirely — Claude uses its own knowledge to fill gaps.
    Successful sources provide real-time ground truth that overrides Claude's priors.
    """
    youtube = all_signals.get("youtube", {})
    trends = all_signals.get("google_trends", {})
    news = all_signals.get("news", {})
    instagram = all_signals.get("instagram", {})
    social = all_signals.get("social", {})
    twitter = social.get("twitter", {})
    tiktok = social.get("tiktok", {})

    lines = [f"## Creator: {creator_name}\n"]

    # --- YouTube ---
    ch = youtube.get("channel", {})
    m = youtube.get("metrics", {})
    videos = youtube.get("recent_videos", [])
    long_form = [v for v in videos if not v.get("is_short")]
    shorts = [v for v in videos if v.get("is_short")]

    lines.append("### YouTube")
    lines.append(f"- Subscribers: {ch.get('subscriber_count', 0):,}")
    lines.append(f"- Total channel views: {ch.get('total_views', 0):,}")
    lines.append(f"- Total videos: {ch.get('video_count', 0):,}")
    lines.append(f"- Country: {ch.get('country', 'unknown')}")
    lines.append(f"- Channel since: {(ch.get('published_at') or '')[:10]}")
    lines.append(f"- Avg views (long-form): {m.get('avg_views', 0):,}")
    lines.append(f"- P10/P50/P90 views: {m.get('p10_views', 0):,} / {m.get('p50_views', 0):,} / {m.get('p90_views', 0):,}")
    lines.append(f"- Engagement rate: {m.get('engagement_rate_pct', 0):.2f}%")
    lines.append(f"- Upload cadence (long-form): every {m.get('upload_cadence_days', '?')} days")
    lines.append(f"- View growth signal (recent vs older): {m.get('growth_signal_pct', 0):.1f}%")
    lines.append(f"- Long-form videos analyzed: {len(long_form)}, Shorts: {len(shorts)}")

    if long_form:
        lines.append("- Recent long-form titles (newest first):")
        for v in long_form[:10]:
            lines.append(f"  • [{v.get('published_at','')[:10]}] \"{v.get('title','')}\" — {v.get('view_count',0):,} views, {v.get('like_count',0):,} likes")

    if shorts:
        lines.append("- Recent Shorts titles (newest first):")
        for v in shorts[:5]:
            lines.append(f"  • [{v.get('published_at','')[:10]}] \"{v.get('title','')}\" — {v.get('view_count',0):,} views")

    desc = (ch.get("description") or "")[:400]
    if desc:
        lines.append(f"- Channel description (excerpt): {desc}")

    # --- Google Trends ---
    lines.append("\n### Google Trends")
    if trends.get("error"):
        lines.append(f"- Error: {trends['error']}")
    else:
        lines.append(f"- Current interest (0-100): {trends.get('current_interest', 'N/A')}")
        lines.append(f"- Trend direction: {trends.get('trend_direction', 'N/A')}")
        lines.append(f"- Peak interest (12mo): {trends.get('peak_interest', 'N/A')}")
        top_queries = trends.get("top_queries", [])
        if top_queries:
            lines.append(f"- Top search queries: {', '.join(str(q) for q in top_queries[:8])}")
        rising = trends.get("rising_queries", [])
        if rising:
            lines.append(f"- Rising queries: {', '.join(str(q) for q in rising[:5])}")

    # --- News ---
    lines.append("\n### News & Web Presence")
    if news.get("error"):
        lines.append(f"- Error: {news['error']}")
    else:
        articles = news.get("articles", [])
        lines.append(f"- Articles found: {len(articles)}")
        for a in articles[:8]:
            lines.append(f"  • [{a.get('source','?')}] \"{a.get('title','')}\" ({(a.get('published_at') or '')[:10]})")

    # --- Instagram ---
    lines.append("\n### Instagram")
    if instagram.get("error"):
        lines.append(f"- Error: {instagram['error']}")
    else:
        ig_m = instagram.get("metrics", {})
        lines.append(f"- Followers: {instagram.get('followers_count', 0):,}")
        lines.append(f"- Following: {instagram.get('follows_count', 0):,}")
        lines.append(f"- Total posts: {instagram.get('media_count', 0):,}")
        lines.append(f"- Avg likes: {ig_m.get('avg_likes', 0):,}")
        lines.append(f"- Avg comments: {ig_m.get('avg_comments', 0):,}")
        lines.append(f"- Engagement rate: {ig_m.get('engagement_rate_pct', 0):.2f}%")
        lines.append(f"- Content mix: {ig_m.get('reels_count',0)} reels, {ig_m.get('images_count',0)} images, {ig_m.get('carousels_count',0)} carousels")
        bio = (instagram.get("biography") or "")[:200]
        if bio:
            lines.append(f"- Bio: {bio}")

    # --- Twitter ---
    lines.append("\n### Twitter / X")
    if not twitter or twitter.get("error"):
        lines.append(f"- Error: {(twitter or {}).get('error', 'No data')}")
    else:
        tw_m = twitter.get("metrics", {})
        lines.append(f"- Handle: @{twitter.get('handle','?')}")
        lines.append(f"- Verified: {twitter.get('verified', False)}")
        lines.append(f"- Tweets analyzed: {twitter.get('tweets_fetched', 0)}")
        lines.append(f"- Avg likes: {tw_m.get('avg_likes', 0):,}")
        lines.append(f"- Avg retweets: {tw_m.get('avg_retweets', 0):,}")
        lines.append(f"- Avg replies: {tw_m.get('avg_replies', 0):,}")
        lines.append(f"- Avg impressions: {tw_m.get('avg_impressions', 0):,}")
        bio = (twitter.get("bio") or "")[:200]
        if bio:
            lines.append(f"- Bio: {bio}")
        recent_tweets = twitter.get("tweets", [])[:5]
        if recent_tweets:
            lines.append("- Recent tweets:")
            for t in recent_tweets:
                pm = t.get("public_metrics", {})
                lines.append(f"  • \"{t.get('text','')[:120]}\" — {pm.get('like_count',0)} likes, {pm.get('impression_count',0)} impressions")

    # --- TikTok ---
    lines.append("\n### TikTok")
    if not tiktok or tiktok.get("error"):
        lines.append(f"- Error: {(tiktok or {}).get('error', 'No data')}")
    else:
        tk_m = tiktok.get("metrics", {})
        lines.append(f"- Followers: {tk_m.get('followers', 'N/A')}")
        lines.append(f"- Total likes: {tk_m.get('total_likes', 'N/A')}")
        lines.append(f"- Video count: {tk_m.get('video_count', 'N/A')}")
        lines.append(f"- Verified: {tk_m.get('verified', False)}")
        lines.append(f"- Bio: {(tk_m.get('bio') or '')[:150]}")

    return "\n".join(lines)


def _build_json_prompt(signal_summary: str) -> str:
    return f"""{signal_summary}

---
Based on the above signals combined with your own knowledge of this creator, return a JSON object with this exact structure:
{{
  "enriched": {{
    "niche_label": "Rich descriptive niche e.g. AI • Tech • Entrepreneurship • Founder Mindset (Kata series)",
    "location": "Full city and country from your knowledge e.g. Bengaluru, Karnataka, India",
    "youtube_notes": "1-2 sentence note about their YouTube strategy, content approach, or notable facts you know",
    "cadence_description": "Human-readable cadence e.g. Consistent 1-2 long-form videos/week + AI-assisted shorts",
    "instagram": {{
      "username": "handle or null",
      "followers": "1.26M or null if unknown",
      "engagement_rate": "~0.6% or null if unknown"
    }},
    "twitter_x": {{
      "handle": "@handle or null",
      "followers": "246K or null if unknown",
      "bio": "bio text or null if unknown"
    }},
    "linkedin": {{
      "url": "profile URL or null",
      "followers": "78K or null if unknown"
    }},
    "top_trending_topics": [
      "Specific topic 1 this creator covers that is currently trending",
      "Specific topic 2",
      "Specific topic 3",
      "Specific topic 4",
      "Specific topic 5"
    ],
    "trending_momentum": "Descriptive momentum string e.g. High — Kata series + AI content consistently driving 100K–240K views"
  }},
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
    "platform_diversification": 0,
    "volatility": 0,
    "concentration_risk": 0,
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
  "signal_flags": {{
    "trend": ["string"],
    "social": ["string"]
  }},
  "narrative": "2-3 paragraph investment thesis for this creator as an AdSense revenue opportunity"
}}

Scoring guide (0-100):
- growth: subscriber + view trajectory, recent vs older video performance
- engagement: likes/views ratio, comment activity, community interaction
- monetization: AdSense potential — niche CPM tier (finance=high, entertainment=low), long-form ratio, advertiser safety. Apply country RPM discount for India/SE Asia creators.
- consistency: upload frequency and regularity
- trend_alignment: Google Trends data + your knowledge of topic demand
- platform_risk: demonetization risk, policy exposure, controversial content
- platform_diversification: active presence across YouTube + Instagram + Twitter + TikTok — use your knowledge if API data is missing
- volatility: consistency of view counts — tight P10/P90 range = low volatility = high score
- concentration_risk: single niche/topic dependency — diversified topics = lower concentration
- overall: weighted synthesis of all above

forecast_adjustment: multiply P10/P50/P90 baseline views up or down based on momentum signals.
Use 1.0 as neutral. Bullish momentum → p90_multiplier up to 1.5. Risk signals → p10_multiplier down to 0.6.

For enriched fields: use your actual knowledge of this creator. If you don't know something, use null.
For risk_flags and bullish_signals: go beyond the measured data — draw on your knowledge of this creator's content patterns, niche trajectory, and market context.
For narrative: write a specific investment thesis referencing the creator's actual content, known series, and competitive positioning."""


def _normalize_scores(result: dict) -> dict:
    if "scores" in result:
        for k, v in result["scores"].items():
            if isinstance(v, float) and v <= 1.0:
                result["scores"][k] = round(v * 100)
            else:
                result["scores"][k] = int(v)
    return result


async def _claude_synthesize(creator_name: str, all_signals: dict) -> dict:
    signal_summary = _build_signal_summary(creator_name, all_signals)
    prompt = _build_json_prompt(signal_summary)

    response = await _claude_client.messages.create(
        model=settings.claude_model,
        max_tokens=4096,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.3,
    )
    raw = response.content[0].text

    raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
    raw = re.sub(r"\s*```$", "", raw.strip())

    result = json.loads(raw)
    result = _normalize_scores(result)
    result["synthesis_method"] = "claude"
    return result


async def _llm_synthesize(creator_name: str, all_signals: dict) -> dict:
    signal_summary = _build_signal_summary(creator_name, all_signals)
    prompt = _build_json_prompt(signal_summary)

    response = await _groq_client.chat.completions.create(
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

    result = json.loads(raw)
    result = _normalize_scores(result)
    result["synthesis_method"] = "groq"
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

    # --- AdSense monetization score (0-100) ---
    # Based purely on AdSense signals: niche CPM tier, long-form ratio, advertiser safety
    description = (channel.get("description") or "").lower()
    keywords = (channel.get("keywords") or "").lower()
    combined = description + " " + keywords

    # Niche CPM tier → base score
    niche = _detect_niche(combined)
    niche_base = {
        "finance": 90, "business": 80, "tech": 75, "education": 65,
        "health": 60, "beauty": 55, "food": 50, "travel": 50,
        "gaming": 45, "entertainment": 40, "general": 40,
    }.get(niche, 40)
    monetization_score = niche_base

    # Long-form content ratio bonus (long-form has much higher RPM than Shorts)
    lf_count = len([v for v in youtube.get("recent_videos", []) if not v.get("is_short")])
    total_count = max(1, len(youtube.get("recent_videos", [])))
    lf_ratio = lf_count / total_count
    if lf_ratio >= 0.5:
        monetization_score = min(95, monetization_score + 10)

    # Demonetization risk penalty
    demonetization_keywords = ["political", "controversy", "war", "gun", "drug", "violence", "nsfw", "adult"]
    if any(w in combined for w in demonetization_keywords):
        monetization_score = max(10, monetization_score - 15)

    ig_metrics = instagram.get("metrics", {})
    ig_er = ig_metrics.get("engagement_rate_pct", 0) or 0

    # --- Platform risk score (0-100, lower = more risky) ---
    platform_risk = 70  # default moderate-safe
    subs = channel.get("subscriber_count", 0) or 0
    if subs > 10_000_000:
        platform_risk = 85  # large channels rarely demonetized
    elif subs < 100_000:
        platform_risk = 50

    # --- Platform diversification (0-100): active platform count ---
    active_platforms = 1  # YouTube always present
    if not instagram.get("error"):
        active_platforms += 1
    if social.get("twitter") and not social["twitter"].get("error"):
        active_platforms += 1
    if social.get("tiktok") and not social["tiktok"].get("error"):
        active_platforms += 1
    if social.get("linkedin") and not social["linkedin"].get("error"):
        active_platforms += 1
    platform_diversification = {1: 40, 2: 55, 3: 70, 4: 80, 5: 90}.get(active_platforms, 40)

    # --- Volatility (0-100, higher = less volatile = better) ---
    p10 = metrics.get("p10_views", 0) or 0
    p50 = metrics.get("p50_views", 1) or 1
    p90 = metrics.get("p90_views", 0) or 0
    spread_ratio = (p90 - p10) / p50 if p50 > 0 else 3.0
    if spread_ratio < 0.5:
        volatility_score = 90
    elif spread_ratio < 1.0:
        volatility_score = 75
    elif spread_ratio < 2.0:
        volatility_score = 60
    elif spread_ratio < 3.0:
        volatility_score = 45
    else:
        volatility_score = 30

    # --- Concentration risk (0-100, higher = lower concentration = better) ---
    if monetization_score >= 70 and platform_diversification >= 70:
        concentration_risk = 85
    elif monetization_score >= 50 or platform_diversification >= 70:
        concentration_risk = 65
    else:
        concentration_risk = 45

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

    # --- Trend & social signal flags ---
    trend_flags = []
    social_flags = []

    trend_direction = trends.get("trend_direction", "")
    if trend_direction == "rising":
        trend_flags.append("Topics trending up")
    elif trend_direction == "stable":
        trend_flags.append("Stable search interest")
    if trends.get("top_queries"):
        trend_flags.append("Strong SEO footprint")
    if view_growth >= 0:
        trend_flags.append("Consistent top results")
    if not controversy_signals:
        social_flags.append("No controversy flags")
    if active_platforms >= 3:
        social_flags.append("Cross-platform momentum")
    if ig_er > 3:
        social_flags.append(f"Strong Instagram engagement: {ig_er:.1f}%")

    # --- Narrative ---
    avg_views = metrics.get("avg_views", 0) or 0
    subs_fmt = f"{subs / 1_000_000:.1f}M" if subs >= 1_000_000 else f"{subs:,}"
    narrative = (
        f"{creator_name} is a content creator with {subs_fmt} subscribers and an average of "
        f"{avg_views:,.0f} views per video. "
        f"Engagement rate stands at {er:.1f}%, with uploads every {cadence:.0f} days on average. "
        f"Growth momentum is {'strong' if growth_score >= 70 else 'moderate' if growth_score >= 50 else 'weak'}. "
        f"AdSense potential scores {monetization_score}/100 — niche: {niche}, "
        f"long-form ratio: {lf_ratio:.0%}. "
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
            "platform_diversification": platform_diversification,
            "volatility": volatility_score,
            "concentration_risk": concentration_risk,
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
        "signal_flags": {"trend": trend_flags, "social": social_flags},
        "narrative": narrative,
        "synthesis_method": "rules_based",
    }


SHORTS_CPM = 0.05  # YouTube Shorts RPM ~$0.03–0.07 per 1000 views


def compute_revenue_proxy(youtube_data: dict) -> dict:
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
        "revenue_source": "adsense_only",
        "niche_detected": niche,
        "long_form": {
            "adsense_cpm_usd": cpm,
            "videos_per_month_est": lf_per_month,
            "avg_views": lf_avg,
            "monthly_adsense_p10_usd": lf_rev(lf_p10),
            "monthly_adsense_p50_usd": lf_rev(lf_p50),
            "monthly_adsense_p90_usd": lf_rev(lf_p90),
            "monthly_adsense_avg_usd": lf_rev(lf_avg),
        },
        "shorts": {
            "adsense_cpm_usd": SHORTS_CPM,
            "videos_per_month_est": sh_per_month,
            "avg_views": sh_avg,
            "monthly_adsense_p10_usd": sh_rev(sh_p10),
            "monthly_adsense_p50_usd": sh_rev(sh_p50),
            "monthly_adsense_p90_usd": sh_rev(sh_p90),
            "monthly_adsense_avg_usd": sh_rev(sh_avg),
        },
        "combined_monthly_adsense": {
            "p10_usd": round(lf_rev(lf_p10) + sh_rev(sh_p10), 2),
            "p50_usd": round(lf_rev(lf_p50) + sh_rev(sh_p50), 2),
            "p90_usd": round(lf_rev(lf_p90) + sh_rev(sh_p90), 2),
            "avg_usd": round(lf_rev(lf_avg) + sh_rev(sh_avg), 2),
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
