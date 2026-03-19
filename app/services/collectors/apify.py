import asyncio

import httpx

from app.core.config import settings

BASE_URL = "https://api.apify.com/v2"

def _actors():
    return {
        "twitter": settings.apify_actor_twitter,
        "tiktok": settings.apify_actor_tiktok,
        "linkedin": settings.apify_actor_linkedin,
    }


async def _run_actor(client: httpx.AsyncClient, actor_id: str, input_data: dict) -> list[dict]:
    """Run an Apify actor synchronously (waits for completion).
    Apify URLs use ~ as separator, not /."""
    actor_path = actor_id.replace("/", "~")
    resp = await client.post(
        f"{BASE_URL}/acts/{actor_path}/run-sync-get-dataset-items",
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
                _actors()["twitter"],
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
                _actors()["tiktok"],
                {"profiles": [tiktok_handle], "resultsPerPage": 20},
            )
            first = items[0] if items else {}
            return {
                "handle": tiktok_handle,
                "metrics": _tiktok_metrics(first),
                "recent_videos": len(items),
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
                _actors()["linkedin"],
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


def _tiktok_metrics(item: dict) -> dict:
    # Actor returns video items — author stats are in authorMeta
    author = item.get("authorMeta", {})
    return {
        "followers": author.get("fans"),
        "following": author.get("following"),
        "total_likes": author.get("heart"),
        "video_count": author.get("video"),
        "verified": author.get("verified"),
        "nickname": author.get("nickName"),
        "bio": author.get("signature"),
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
