"""
Audience sentiment — do people LOVE this creator, or are they turning on them?

A loyal, positive audience is a leading indicator of income stability (sentiment
sours before the money drops). We sample real comments on the creator's recent
videos and classify them with the LLM into positive / neutral / negative.

Honest note: this is a NEW signal — it is surfaced and shown, but is NOT yet
weighted into the deterministic score until it's been back-tested (same
discipline that caught the engagement flaw). The LLM only classifies text; it
does not set the score.
"""

from __future__ import annotations

import json

import httpx

from app.core.config import settings
from app.services.collectors import yt_keys

_YT = "https://www.googleapis.com/youtube/v3"


async def _fetch_comments(video_ids: list[str], per_video: int = 15, max_total: int = 45) -> list[str]:
    comments: list[str] = []
    async with httpx.AsyncClient(timeout=15) as client:
        for vid in video_ids[:5]:
            try:
                resp = await yt_keys.get(client, f"{_YT}/commentThreads", {
                    "part": "snippet", "videoId": vid, "maxResults": per_video,
                    "order": "relevance", "textFormat": "plainText",
                })
                if resp.status_code != 200:
                    continue
                for it in resp.json().get("items", []):
                    txt = it["snippet"]["topLevelComment"]["snippet"].get("textDisplay", "")
                    if txt:
                        comments.append(txt[:220])
                        if len(comments) >= max_total:
                            return comments
            except Exception:
                continue
    return comments


async def _classify(comments: list[str], timeout: float = 25.0) -> dict:
    key = (settings.openai_api_key or "").strip()
    if not key or not comments:
        return {"available": False}
    prompt = (
        "Classify each audience comment about a content creator as positive, "
        "neutral, or negative toward the creator. Positive = praise/loyalty/"
        "excitement; negative = criticism/disappointment/'fell off'/hostility. "
        'Return STRICT JSON: {"positive": int, "neutral": int, "negative": int, '
        '"summary": str (one honest sentence on how the audience feels)}. '
        "Counts must sum to the number of comments given.\n\nComments:\n"
        + "\n".join(f"- {c}" for c in comments)
    )
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": settings.openai_model or "gpt-4o-mini",
                      "messages": [{"role": "user", "content": prompt}],
                      "response_format": {"type": "json_object"},
                      "temperature": 0.0, "max_tokens": 200},
            )
        if resp.status_code != 200:
            return {"available": False}
        d = json.loads(resp.json()["choices"][0]["message"]["content"])
    except Exception:
        return {"available": False}

    pos, neu, neg = int(d.get("positive", 0)), int(d.get("neutral", 0)), int(d.get("negative", 0))
    total = pos + neu + neg
    if total == 0:
        return {"available": False}
    return {
        "available": True,
        "sentiment_score": round(pos / total * 100),          # % positive
        "positive": pos, "neutral": neu, "negative": neg,
        "sample_size": total,
        "summary": d.get("summary"),
    }


async def audience_sentiment(recent_videos: list[dict]) -> dict:
    vids = [v.get("video_id") for v in (recent_videos or [])
            if v.get("video_id") and not v.get("is_short")][:5]
    if not vids:
        return {"available": False}
    comments = await _fetch_comments(vids)
    return await _classify(comments)
