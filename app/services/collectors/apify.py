import asyncio

import httpx

from app.core.config import settings

BASE_URL = "https://api.apify.com/v2"

# Apify actor IDs for each platform
ACTORS = {
    "twitter": "quacker/twitter-scraper",
    "tiktok": "clockworks/tiktok-profile-scraper",
    "linkedin": "curious_coder/linkedin-profile-scraper",
}


async def _run_actor(client: httpx.AsyncClient, actor_id: str, input_data: dict) -> list[dict]:
    """Run an Apify actor synchronously (waits for completion)."""
    resp = await client.post(
        f"{BASE_URL}/acts/{actor_id}/run-sync-get-dataset-items",
        params={"token": settings.apify_api_key},
        json=input_data,
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()


async def collect_twitter(creator_name: str, twitter_handle: str | None = None) -> dict:
    if not settings.apify_api_key:
        return {"error": "Apify API key not configured"}

    handle = twitter_handle or creator_name
    async with httpx.AsyncClient() as client:
        try:
            items = await _run_actor(
                client,
                ACTORS["twitter"],
                {
                    "searchTerms": [handle],
                    "maxItems": 20,
                    "queryType": "Latest",
                },
            )
            tweets = items[:20] if items else []
            return {
                "handle": handle,
                "tweets_fetched": len(tweets),
                "tweets": tweets,
                "metrics": _twitter_metrics(tweets),
            }
        except Exception as e:
            return {"error": str(e)}


async def collect_tiktok(tiktok_handle: str | None = None, creator_name: str = "") -> dict:
    if not settings.apify_api_key:
        return {"error": "Apify API key not configured"}

    if not tiktok_handle:
        return {"error": "TikTok handle not provided"}

    async with httpx.AsyncClient() as client:
        try:
            items = await _run_actor(
                client,
                ACTORS["tiktok"],
                {"profiles": [tiktok_handle], "resultsPerPage": 20},
            )
            return {
                "handle": tiktok_handle,
                "raw": items[0] if items else {},
                "metrics": _tiktok_metrics(items[0] if items else {}),
            }
        except Exception as e:
            return {"error": str(e)}


async def collect_linkedin(linkedin_url: str | None = None, creator_name: str = "") -> dict:
    if not settings.apify_api_key:
        return {"error": "Apify API key not configured"}

    if not linkedin_url:
        return {"error": "LinkedIn URL not provided"}

    async with httpx.AsyncClient() as client:
        try:
            items = await _run_actor(
                client,
                ACTORS["linkedin"],
                {"profileUrls": [linkedin_url]},
            )
            return {
                "url": linkedin_url,
                "raw": items[0] if items else {},
            }
        except Exception as e:
            return {"error": str(e)}


def _twitter_metrics(tweets: list[dict]) -> dict:
    if not tweets:
        return {}
    likes = [t.get("likeCount", 0) for t in tweets]
    retweets = [t.get("retweetCount", 0) for t in tweets]
    replies = [t.get("replyCount", 0) for t in tweets]
    return {
        "avg_likes": round(sum(likes) / len(likes)),
        "avg_retweets": round(sum(retweets) / len(retweets)),
        "avg_replies": round(sum(replies) / len(replies)),
        "tweets_analyzed": len(tweets),
    }


def _tiktok_metrics(profile: dict) -> dict:
    stats = profile.get("stats", {})
    return {
        "followers": stats.get("followerCount"),
        "following": stats.get("followingCount"),
        "total_likes": stats.get("heartCount"),
        "video_count": stats.get("videoCount"),
    }


async def collect(
    creator_name: str,
    twitter_handle: str | None = None,
    tiktok_handle: str | None = None,
    linkedin_url: str | None = None,
) -> dict:
    """Run all Apify collectors in parallel."""
    twitter_task = collect_twitter(creator_name, twitter_handle)
    tiktok_task = collect_tiktok(tiktok_handle, creator_name)
    linkedin_task = collect_linkedin(linkedin_url, creator_name)

    twitter_data, tiktok_data, linkedin_data = await asyncio.gather(
        twitter_task, tiktok_task, linkedin_task
    )

    return {
        "twitter": twitter_data,
        "tiktok": tiktok_data,
        "linkedin": linkedin_data,
    }
