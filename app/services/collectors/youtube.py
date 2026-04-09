import re
from datetime import datetime, timezone

import httpx

from app.core.config import settings

BASE_URL = "https://www.googleapis.com/youtube/v3"


def _parse_channel_input(channel_input: str) -> dict:
    """
    Accept channel ID (UCxxx), handle (@name), or full YouTube URL.
    Returns dict with resolved type and value.
    """
    channel_input = channel_input.strip()

    # Full URL patterns
    handle_match = re.search(r"youtube\.com/@([\w.]+)", channel_input)
    if handle_match:
        return {"type": "handle", "value": f"@{handle_match.group(1)}"}

    channel_url_match = re.search(r"youtube\.com/channel/(UC[\w-]+)", channel_input)
    if channel_url_match:
        return {"type": "id", "value": channel_url_match.group(1)}

    # Bare handle
    if channel_input.startswith("@"):
        return {"type": "handle", "value": channel_input}

    # Bare channel ID
    if channel_input.startswith("UC"):
        return {"type": "id", "value": channel_input}

    # Fallback: treat as handle
    return {"type": "handle", "value": f"@{channel_input}"}


async def _resolve_channel_id(client: httpx.AsyncClient, channel_input: str) -> str | None:
    parsed = _parse_channel_input(channel_input)

    if parsed["type"] == "id":
        return parsed["value"]

    # Resolve handle to channel ID via search
    resp = await client.get(
        f"{BASE_URL}/search",
        params={
            "part": "snippet",
            "q": parsed["value"],
            "type": "channel",
            "maxResults": 1,
            "key": settings.youtube_api_key,
        },
    )
    resp.raise_for_status()
    items = resp.json().get("items", [])
    if not items:
        return None
    return items[0]["snippet"]["channelId"]


async def _fetch_channel_metadata(client: httpx.AsyncClient, channel_id: str) -> dict:
    resp = await client.get(
        f"{BASE_URL}/channels",
        params={
            "part": "snippet,statistics,brandingSettings,contentDetails",
            "id": channel_id,
            "key": settings.youtube_api_key,
        },
    )
    resp.raise_for_status()
    items = resp.json().get("items", [])
    if not items:
        return {}

    item = items[0]
    snippet = item.get("snippet", {})
    stats = item.get("statistics", {})
    branding = item.get("brandingSettings", {}).get("channel", {})

    return {
        "channel_id": channel_id,
        "name": snippet.get("title"),
        "handle": snippet.get("customUrl"),
        "description": snippet.get("description"),
        "thumbnail_url": snippet.get("thumbnails", {}).get("high", {}).get("url"),
        "country": snippet.get("country"),
        "published_at": snippet.get("publishedAt"),
        "subscriber_count": int(stats.get("subscriberCount", 0)),
        "video_count": int(stats.get("videoCount", 0)),
        "total_views": int(stats.get("viewCount", 0)),
        "keywords": branding.get("keywords"),
    }


async def _fetch_recent_videos(client: httpx.AsyncClient, channel_id: str, max_results: int = 50) -> list[dict]:
    # Get uploads playlist ID
    resp = await client.get(
        f"{BASE_URL}/channels",
        params={
            "part": "contentDetails",
            "id": channel_id,
            "key": settings.youtube_api_key,
        },
    )
    resp.raise_for_status()
    items = resp.json().get("items", [])
    if not items:
        return []

    uploads_playlist = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]

    # Get video IDs from uploads playlist
    resp = await client.get(
        f"{BASE_URL}/playlistItems",
        params={
            "part": "contentDetails,snippet",
            "playlistId": uploads_playlist,
            "maxResults": max_results,
            "key": settings.youtube_api_key,
        },
    )
    resp.raise_for_status()
    playlist_items = resp.json().get("items", [])
    video_ids = [item["contentDetails"]["videoId"] for item in playlist_items]

    if not video_ids:
        return []

    # Fetch full stats for each video
    resp = await client.get(
        f"{BASE_URL}/videos",
        params={
            "part": "snippet,statistics,contentDetails",
            "id": ",".join(video_ids),
            "key": settings.youtube_api_key,
        },
    )
    resp.raise_for_status()

    videos = []
    for item in resp.json().get("items", []):
        snippet = item.get("snippet", {})
        stats = item.get("statistics", {})
        duration = item.get("contentDetails", {}).get("duration", "")
        # Flag Shorts: duration <= 60s (PT60S or less)
        is_short = _is_short(duration)
        videos.append({
            "video_id": item["id"],
            "title": snippet.get("title"),
            "description": snippet.get("description", "")[:500],
            "published_at": snippet.get("publishedAt"),
            "thumbnail_url": snippet.get("thumbnails", {}).get("high", {}).get("url"),
            "tags": snippet.get("tags", []),
            "view_count": int(stats.get("viewCount", 0)),
            "like_count": int(stats.get("likeCount", 0)),
            "comment_count": int(stats.get("commentCount", 0)),
            "duration": duration,
            "is_short": is_short,
        })

    return videos


def _is_short(duration: str) -> bool:
    """Returns True if ISO 8601 duration is <= 60 seconds."""
    import re as _re
    if not duration:
        return False
    m = _re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", duration)
    if not m:
        return False
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2) or 0)
    seconds = int(m.group(3) or 0)
    total = hours * 3600 + minutes * 60 + seconds
    return total <= 60


def _compute_metrics(channel: dict, videos: list[dict]) -> dict:
    if not videos:
        return {}

    # Separate Shorts from long-form for cleaner metrics
    long_form = [v for v in videos if not v.get("is_short")]
    shorts = [v for v in videos if v.get("is_short")]

    # Use long-form for primary metrics if available, else fall back to all
    primary = long_form if long_form else videos

    view_counts = [v["view_count"] for v in primary]
    like_counts = [v["like_count"] for v in primary]
    comment_counts = [v["comment_count"] for v in primary]

    avg_views = sum(view_counts) / len(view_counts)
    avg_likes = sum(like_counts) / len(like_counts)
    avg_comments = sum(comment_counts) / len(comment_counts)

    # Engagement rate = (likes + comments) / views
    engagement_rate = (
        (avg_likes + avg_comments) / avg_views * 100 if avg_views > 0 else 0
    )

    # P10 / P50 / P90 views
    sorted_views = sorted(view_counts)
    n = len(sorted_views)
    p10 = sorted_views[max(0, int(n * 0.10) - 1)]
    p50 = sorted_views[max(0, int(n * 0.50) - 1)]
    p90 = sorted_views[min(n - 1, int(n * 0.90))]

    # Upload cadence (days between long-form videos — Shorts excluded to avoid noise)
    cadence_days = None
    cadence_source = long_form if long_form else videos
    dated = [v for v in cadence_source if v.get("published_at")]
    if len(dated) >= 2:
        dates = sorted(
            [datetime.fromisoformat(v["published_at"].replace("Z", "+00:00")) for v in dated],
            reverse=True,
        )
        gaps = [(dates[i] - dates[i + 1]).days for i in range(len(dates) - 1)]
        cadence_days = round(sum(gaps) / len(gaps), 1)

    # Growth signal: compare newest half vs oldest half (long-form only, newest-first order)
    mid = n // 2
    recent_views = [v["view_count"] for v in primary[:mid]] if mid > 0 else view_counts
    older_views = [v["view_count"] for v in primary[mid:]] if mid > 0 else view_counts
    recent_avg = sum(recent_views) / max(1, len(recent_views))
    older_avg = sum(older_views) / max(1, len(older_views))
    growth_signal = round((recent_avg - older_avg) / max(1, older_avg) * 100, 1)

    return {
        "subscriber_count": channel.get("subscriber_count", 0),
        "avg_views": round(avg_views),
        "avg_likes": round(avg_likes),
        "avg_comments": round(avg_comments),
        "engagement_rate_pct": round(engagement_rate, 2),
        "p10_views": p10,
        "p50_views": p50,
        "p90_views": p90,
        "upload_cadence_days": cadence_days,
        "growth_signal_pct": growth_signal,
        "videos_analyzed": n,
        "long_form_count": len(long_form),
        "shorts_count": len(shorts),
    }


async def collect(channel_input: str) -> dict:
    async with httpx.AsyncClient(timeout=30) as client:
        channel_id = await _resolve_channel_id(client, channel_input)
        if not channel_id:
            return {"error": f"Could not resolve channel: {channel_input}"}

        channel = await _fetch_channel_metadata(client, channel_id)
        videos = await _fetch_recent_videos(client, channel_id)
        metrics = _compute_metrics(channel, videos)

        return {
            "channel": channel,
            "recent_videos": videos,
            "metrics": metrics,
        }
