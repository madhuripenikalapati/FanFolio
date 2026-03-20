import httpx

from app.core.config import settings

BASE_URL = "https://api.apify.com/v2"


async def collect(instagram_username: str | None = None) -> dict:
    """
    Collect Instagram profile data via Apify (apify/instagram-profile-scraper).
    No Meta token needed — scrapes public profile.
    """
    if not instagram_username:
        return {"error": "No Instagram username provided"}

    if not settings.apify_api_key:
        return {"error": "Apify API key not configured"}

    # Strip leading @ if present
    username = instagram_username.lstrip("@")
    actor_path = settings.apify_actor_instagram.replace("/", "~")

    async with httpx.AsyncClient(timeout=60) as client:
        try:
            resp = await client.post(
                f"{BASE_URL}/acts/{actor_path}/run-sync-get-dataset-items",
                params={"token": settings.apify_api_key},
                json={"usernames": [username]},
            )
            resp.raise_for_status()
            items = resp.json()

            if not items:
                return {"error": f"No Instagram data returned for @{username}"}

            profile = items[0]
            return _parse_profile(profile)

        except Exception as e:
            return {"error": str(e)}


def _parse_profile(profile: dict) -> dict:
    followers = profile.get("followersCount") or 0
    following = profile.get("followsCount") or 0
    posts_count = profile.get("postsCount") or 0

    # Recent posts — actor returns them under "latestPosts"
    posts = profile.get("latestPosts") or []
    metrics = _compute_metrics(posts, followers)

    return {
        "username": profile.get("username"),
        "full_name": profile.get("fullName"),
        "biography": profile.get("biography"),
        "followers_count": followers,
        "follows_count": following,
        "media_count": posts_count,
        "is_verified": profile.get("verified") or False,
        "profile_pic_url": profile.get("profilePicUrl"),
        "external_url": profile.get("externalUrl"),
        "recent_media": [
            {
                "id": p.get("id"),
                "type": p.get("type"),
                "caption": (p.get("caption") or "")[:200],
                "likes": p.get("likesCount") or 0,
                "comments": p.get("commentsCount") or 0,
                "timestamp": p.get("timestamp"),
                "url": p.get("url"),
            }
            for p in posts[:20]
        ],
        "metrics": metrics,
    }


def _compute_metrics(posts: list, followers: int) -> dict:
    if not posts:
        return {}

    likes = [p.get("likesCount") or 0 for p in posts]
    comments = [p.get("commentsCount") or 0 for p in posts]
    n = len(posts)

    avg_likes = sum(likes) / n
    avg_comments = sum(comments) / n
    engagement_rate = ((avg_likes + avg_comments) / followers * 100) if followers > 0 else 0

    reels = [p for p in posts if p.get("type") == "Video"]
    images = [p for p in posts if p.get("type") == "Image"]
    carousels = [p for p in posts if p.get("type") == "Sidecar"]

    return {
        "avg_likes": round(avg_likes),
        "avg_comments": round(avg_comments),
        "engagement_rate_pct": round(engagement_rate, 2),
        "reels_count": len(reels),
        "images_count": len(images),
        "carousels_count": len(carousels),
        "posts_analyzed": n,
    }
