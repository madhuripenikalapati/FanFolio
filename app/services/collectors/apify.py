from __future__ import annotations

import asyncio

import httpx

from app.core.config import settings
from app.services.collectors import apify_keys

BASE_URL = "https://api.apify.com/v2"


class ApifyOutOfCredit(Exception):
    """Every pooled Apify account has used up its plan's usage for the month.

    This is not a slow or failed read: retrying will not help until an account has
    credit again, so callers report it as its own reason."""


async def _run_actor(client: httpx.AsyncClient, actor_id: str, input_data: dict) -> list[dict]:
    """Run an Apify actor synchronously, rotating pooled tokens on a quota/limit
    error. Apify URLs use ~ as separator, not /."""
    actor_path = actor_id.replace("/", "~")
    url = f"{BASE_URL}/acts/{actor_path}/run-sync-get-dataset-items"
    attempts = max(1, apify_keys.count())
    for _ in range(attempts):
        token = apify_keys.current()
        resp = await client.post(url, params={"token": token}, json=input_data, timeout=120)
        if apify_keys.is_quota_status(resp.status_code):
            apify_keys.rest(token, resp.status_code)      # this token, not "whichever is current now"
            if apify_keys.available() == 0:
                break
            continue
        resp.raise_for_status()
        return resp.json()
    raise ApifyOutOfCredit(f"Apify refused the run on all {attempts} account(s): HTTP {resp.status_code}")


async def collect_twitter(creator_name: str, twitter_handle: str | None = None) -> dict:
    """Use native Twitter API v2 (bearer token). Apify not needed for Twitter."""
    from app.services.collectors.twitter import collect as twitter_collect
    return await twitter_collect(twitter_handle or creator_name)


async def collect_instagram_light(instagram_username: str | None = None) -> dict:
    """Followers-only Instagram fetch (one Apify call) — fast, for concentration."""
    if not settings.apify_api_key or not instagram_username:
        return {"error": "not available"}
    async with httpx.AsyncClient() as client:
        try:
            details = await _run_actor(
                client,
                settings.apify_actor_instagram,
                {"directUrls": [f"https://www.instagram.com/{instagram_username}/"],
                 "resultsType": "details"},
            )
            p = details[0] if details else {}
            return {
                "username": instagram_username,
                "followers_count": p.get("followersCount"),
                "media_count": p.get("postsCount") or p.get("mediaCount"),
                "verified": p.get("verified"),
            }
        except ApifyOutOfCredit as e:
            return {"error": str(e), "reason": "out_of_credit"}
        except Exception as e:
            return {"error": str(e)}


async def collect_instagram(instagram_username: str | None = None) -> dict:
    if not settings.apify_api_key:
        return {"error": "Apify API key not configured"}

    if not instagram_username:
        return {"error": "Instagram username not provided"}

    async with httpx.AsyncClient() as client:
        try:
            # Profile details (followers) and recent posts (engagement, brand posts)
            # are two actor runs, each 30-75s and unpredictable. Run them together,
            # each with its own deadline, and keep whichever arrives: losing both
            # because one was slow changed a creator's whole result.
            url = f"https://www.instagram.com/{instagram_username}/"

            out_of_credit = False

            async def within(coro, seconds: float):
                nonlocal out_of_credit
                try:
                    return await asyncio.wait_for(coro, timeout=seconds)
                except ApifyOutOfCredit:
                    out_of_credit = True
                    return None
                except Exception:
                    return None

            details, post_items = await asyncio.gather(
                within(_run_actor(client, settings.apify_actor_instagram,
                                  {"directUrls": [url], "resultsType": "details"}), 50),
                within(_run_actor(client, settings.apify_actor_instagram,
                                  {"directUrls": [url], "resultsType": "posts",
                                   "resultsLimit": 30}), 70),   # ~2 months for a daily poster
            )
            if not details and not post_items:
                if out_of_credit:
                    return {"error": "The account that reads Instagram is out of credit", "reason": "out_of_credit"}
                return {"error": "Instagram could not be read in time", "reason": "timeout"}
            profile = details[0] if details else {}
            posts_source = "posts"
            if not post_items:
                # the profile carries its 12 latest posts (no play counts): fewer, but better than none
                post_items, posts_source = profile.get("latestPosts") or [], "profile_latest"
            posts = [p for p in (post_items or []) if "error" not in p]
            parsed = _parse_instagram(instagram_username, profile, posts)
            parsed["posts_source"] = posts_source
            return parsed
        except Exception as e:
            return {"error": str(e)}


async def collect_tiktok(tiktok_handle: str | None = None) -> dict:
    if not settings.apify_api_key:
        return {"error": "Apify API key not configured"}

    if not tiktok_handle:
        return {"error": "TikTok handle not provided"}

    async with httpx.AsyncClient() as client:
        try:
            items = await _run_actor(
                client,
                settings.apify_actor_tiktok,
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


async def collect_linkedin(linkedin_url: str | None = None) -> dict:
    if not settings.apify_api_key:
        return {"error": "Apify API key not configured"}

    if not linkedin_url:
        return {"error": "LinkedIn URL not provided"}

    async with httpx.AsyncClient() as client:
        try:
            items = await _run_actor(
                client,
                settings.apify_actor_linkedin,
                {"profileUrls": [linkedin_url]},
            )
            return {
                "url": linkedin_url,
                "raw": items[0] if items else {},
            }
        except Exception as e:
            return {"error": str(e)}


def _parse_instagram(username: str, profile: dict, posts: list[dict]) -> dict:
    # resultsType="details" fields
    owner = profile.get("username") or profile.get("ownerUsername") or username
    followers = profile.get("followersCount", 0) or 0
    follows = profile.get("followsCount", 0) or 0
    biography = profile.get("biography", "")
    full_name = profile.get("fullName", "") or profile.get("ownerFullName", "")
    media_count = profile.get("postsCount", len(posts))

    likes = [p.get("likesCount", 0) or 0 for p in posts]
    comments = [p.get("commentsCount", 0) or 0 for p in posts]
    avg_likes = sum(likes) / len(likes) if likes else 0
    avg_comments = sum(comments) / len(comments) if comments else 0
    engagement_rate = ((avg_likes + avg_comments) / followers * 100) if followers > 0 else 0

    reels = [p for p in posts if p.get("type") == "Video"]
    images = [p for p in posts if p.get("type") == "Image"]
    carousels = [p for p in posts if p.get("type") == "Sidecar"]

    return {
        "username": owner,
        "name": full_name,
        "biography": biography,
        "followers_count": followers,
        "follows_count": follows,
        "media_count": media_count,
        "recent_media": posts[:30],
        "metrics": {
            "avg_likes": round(avg_likes),
            "avg_comments": round(avg_comments),
            "engagement_rate_pct": round(engagement_rate, 2),
            "reels_count": len(reels),
            "images_count": len(images),
            "carousels_count": len(carousels),
            "posts_analyzed": len(posts),
        },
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
    twitter_data, tiktok_data, linkedin_data = await asyncio.gather(
        collect_twitter(creator_name, twitter_handle),
        collect_tiktok(tiktok_handle),
        collect_linkedin(linkedin_url),
    )

    return {
        "twitter": twitter_data,
        "tiktok": tiktok_data,
        "linkedin": linkedin_data,
    }
