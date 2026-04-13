"""
Creator Outreach Extractor
==========================
Finds YouTube creators across top growing niches, extracts business emails
and Instagram handles, and saves to an Excel file for outreach.

Setup:
    pip install google-api-python-client openpyxl pandas tqdm

Usage:
    export YOUTUBE_API_KEY="your_key_here"
    python scripts/creator_outreach_extractor.py

Output:
    scripts/creator_outreach_YYYY-MM-DD.xlsx
"""

import os
import re
import time
import logging
from datetime import date
from dataclasses import dataclass, field, asdict

import pandas as pd
from tqdm import tqdm
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

# ─── Config ──────────────────────────────────────────────────────────────────

YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "")

# Subscriber range to target (mid-tier creators — sweet spot for FanZFolio)
MIN_SUBSCRIBERS = 50_000
MAX_SUBSCRIBERS = 2_000_000

# How many channels to fetch per niche search query
RESULTS_PER_QUERY = 50  # YouTube API max per search is 50

# Output file
OUTPUT_FILE = f"scripts/creator_outreach_{date.today()}.xlsx"

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)s  %(message)s")
log = logging.getLogger(__name__)

# ─── Niche Queries ───────────────────────────────────────────────────────────

# Format: { "Niche Label": [(query, region_code), ...] }
# region_code "IN" = India, "" = global (US/UK/AU/UAE etc.)
NICHES: dict[str, list[tuple[str, str]]] = {
    "AI & Tech Tools": [
        ("AI tools tutorial automation", "IN"),
        ("ChatGPT productivity AI agent", "IN"),
        ("AI tools tutorial automation", ""),
        ("ChatGPT automation tech creator", ""),
    ],
    "Personal Finance": [
        ("personal finance investing India", "IN"),
        ("stock market mutual funds India", "IN"),
        ("personal finance investing beginner", ""),
        ("stock market investing tips", ""),
    ],
    "Health & Longevity": [
        ("health fitness longevity India", "IN"),
        ("diet nutrition wellness India", "IN"),
        ("biohacking longevity health", ""),
        ("fitness nutrition wellness", ""),
    ],
    "Business & Side Hustles": [
        ("business side hustle freelance India", "IN"),
        ("startup entrepreneurship India", "IN"),
        ("side hustle online business", ""),
        ("dropshipping ecommerce business", ""),
    ],
    "Study & Productivity": [
        ("study with me productivity India", "IN"),
        ("exam preparation UPSC JEE productivity", "IN"),
        ("study with me focus productivity", ""),
        ("deep work productivity student", ""),
    ],
    "Skincare & Beauty": [
        ("skincare routine India dermatologist", "IN"),
        ("beauty skincare minimalist India", "IN"),
        ("skincare ingredients routine", ""),
        ("dermatologist skincare tips", ""),
    ],
    "Mental Health & Self-Improvement": [
        ("mental health anxiety India", "IN"),
        ("self improvement mindset India", "IN"),
        ("mental health ADHD anxiety", ""),
        ("self improvement motivation", ""),
    ],
    "Real Estate & Passive Income": [
        ("real estate investing India", "IN"),
        ("passive income real estate India", "IN"),
        ("real estate passive income investing", ""),
        ("rental income property investing", ""),
    ],
    "Career & Job Skills": [
        ("career advice jobs India", "IN"),
        ("resume interview tips India", "IN"),
        ("career development job skills", ""),
        ("LinkedIn career resume tips", ""),
    ],
    "Food & Regional Cuisine": [
        ("Indian street food regional cuisine", "IN"),
        ("homemade recipes Indian cooking", "IN"),
        ("street food travel food vlog", ""),
        ("regional cuisine authentic cooking", ""),
    ],
    "Travel": [
        ("budget travel India solo", "IN"),
        ("travel vlog India solo female", "IN"),
        ("budget travel digital nomad", ""),
        ("solo travel vlog Europe", ""),
    ],
    "Spirituality & Mindfulness": [
        ("spirituality meditation India", "IN"),
        ("astrology manifestation India", "IN"),
        ("mindfulness meditation wellness", ""),
        ("astrology spirituality wellness", ""),
    ],
    "Gaming": [
        ("indie game mobile gaming India", "IN"),
        ("gaming content creator India", "IN"),
        ("indie game review mobile gaming", ""),
        ("gaming content creator commentary", ""),
    ],
    "EV & Sustainability": [
        ("electric vehicle EV India review", "IN"),
        ("sustainable living eco India", "IN"),
        ("electric vehicle EV review", ""),
        ("sustainability climate tech", ""),
    ],
    "Parenting & Family": [
        ("parenting tips India mom dad", "IN"),
        ("homeschooling parenting India", "IN"),
        ("parenting tips family vlog", ""),
        ("homeschooling family routine", ""),
    ],
}

# ─── Data Model ──────────────────────────────────────────────────────────────

@dataclass
class Creator:
    channel_id: str
    channel_name: str
    custom_url: str
    subscribers: int
    total_views: int
    video_count: int
    country: str
    niche: str
    region_target: str          # "India" or "International"
    email: str
    instagram_handle: str
    youtube_channel_url: str
    description_snippet: str
    channel_keywords: str

# ─── Helpers ─────────────────────────────────────────────────────────────────

EMAIL_RE = re.compile(
    r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}",
    re.IGNORECASE,
)

INSTAGRAM_RE = re.compile(
    r"(?:instagram\.com/|ig:|insta:|instagram\s*[@:]\s*|@)([a-zA-Z0-9_.]{3,30})",
    re.IGNORECASE,
)


def extract_email(text: str) -> str:
    """Return first business-looking email found in text, skip generic ones."""
    if not text:
        return ""
    skip = {"noreply", "support", "info", "contact", "admin", "help", "team"}
    for m in EMAIL_RE.finditer(text):
        local = m.group().split("@")[0].lower()
        if local not in skip:
            return m.group().strip()
    return ""


def extract_instagram(text: str) -> str:
    """Return first Instagram handle found in description or links."""
    if not text:
        return ""
    m = INSTAGRAM_RE.search(text)
    if m:
        handle = m.group(1).strip("._")
        if len(handle) >= 3:
            return f"@{handle}"
    return ""


def num(val) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


# ─── YouTube API Calls ───────────────────────────────────────────────────────

def search_channels(youtube, query: str, region_code: str, max_results: int = 50) -> list[str]:
    """Search YouTube for channels matching query. Returns list of channel IDs."""
    channel_ids = []
    next_page = None

    while len(channel_ids) < max_results:
        fetch = min(50, max_results - len(channel_ids))
        params = dict(
            part="snippet",
            q=query,
            type="channel",
            maxResults=fetch,
            order="relevance",
        )
        if region_code:
            params["regionCode"] = region_code
        if next_page:
            params["pageToken"] = next_page

        try:
            resp = youtube.search().list(**params).execute()
        except HttpError as e:
            log.warning("Search error for '%s': %s", query, e)
            break

        for item in resp.get("items", []):
            cid = item.get("snippet", {}).get("channelId") or item.get("id", {}).get("channelId")
            if cid:
                channel_ids.append(cid)

        next_page = resp.get("nextPageToken")
        if not next_page:
            break

    return list(set(channel_ids))


def fetch_channel_details(youtube, channel_ids: list[str]) -> list[dict]:
    """Fetch full channel statistics and branding in batches of 50."""
    results = []
    for i in range(0, len(channel_ids), 50):
        batch = channel_ids[i:i + 50]
        try:
            resp = youtube.channels().list(
                part="snippet,statistics,brandingSettings,topicDetails",
                id=",".join(batch),
            ).execute()
            results.extend(resp.get("items", []))
        except HttpError as e:
            log.warning("Channel fetch error: %s", e)
        time.sleep(0.1)  # stay within quota
    return results


def parse_channel(item: dict, niche: str, region_target: str) -> Creator | None:
    snippet = item.get("snippet", {})
    stats = item.get("statistics", {})
    branding = item.get("brandingSettings", {}).get("channel", {})

    subs = num(stats.get("subscriberCount", 0))
    if not (MIN_SUBSCRIBERS <= subs <= MAX_SUBSCRIBERS):
        return None

    description = snippet.get("description", "")
    keywords = branding.get("keywords", "")
    combined_text = f"{description}\n{keywords}"

    channel_id = item["id"]
    custom = snippet.get("customUrl", "")
    channel_url = f"https://www.youtube.com/{custom}" if custom else f"https://www.youtube.com/channel/{channel_id}"

    return Creator(
        channel_id=channel_id,
        channel_name=snippet.get("title", ""),
        custom_url=custom,
        subscribers=subs,
        total_views=num(stats.get("viewCount", 0)),
        video_count=num(stats.get("videoCount", 0)),
        country=snippet.get("country", ""),
        niche=niche,
        region_target=region_target,
        email=extract_email(combined_text),
        instagram_handle=extract_instagram(combined_text),
        youtube_channel_url=channel_url,
        description_snippet=description[:300].replace("\n", " "),
        channel_keywords=keywords[:200],
    )


# ─── Main ─────────────────────────────────────────────────────────────────────

def main():
    if not YOUTUBE_API_KEY:
        raise SystemExit("ERROR: Set YOUTUBE_API_KEY environment variable before running.")

    youtube = build("youtube", "v3", developerKey=YOUTUBE_API_KEY)

    all_creators: dict[str, Creator] = {}  # channel_id → Creator (dedup)

    for niche, queries in NICHES.items():
        log.info("── Niche: %s ──", niche)

        for query, region_code in queries:
            region_label = "India" if region_code == "IN" else "International"
            log.info("  Searching: '%s' [%s]", query, region_label)

            channel_ids = search_channels(youtube, query, region_code, max_results=RESULTS_PER_QUERY)
            log.info("  Found %d channel IDs", len(channel_ids))

            # Remove already-fetched IDs
            new_ids = [cid for cid in channel_ids if cid not in all_creators]
            if not new_ids:
                continue

            items = fetch_channel_details(youtube, new_ids)
            added = 0
            for item in items:
                creator = parse_channel(item, niche, region_label)
                if creator and creator.channel_id not in all_creators:
                    all_creators[creator.channel_id] = creator
                    added += 1

            log.info("  Added %d creators (total so far: %d)", added, len(all_creators))
            time.sleep(0.5)  # be kind to quota

    # ── Build DataFrame ──
    rows = [asdict(c) for c in all_creators.values()]
    df = pd.DataFrame(rows)

    if df.empty:
        log.warning("No creators found. Check your API key and quota.")
        return

    # ── Sort: India first, then International; by subscribers desc ──
    df["region_sort"] = df["region_target"].apply(lambda x: 0 if x == "India" else 1)
    df = df.sort_values(["region_sort", "subscribers"], ascending=[True, False]).drop(columns=["region_sort"])

    # ── Stats ──
    total = len(df)
    with_email = df["email"].astype(bool).sum()
    with_ig = df["instagram_handle"].astype(bool).sum()
    india = (df["region_target"] == "India").sum()
    intl = (df["region_target"] == "International").sum()

    log.info("─" * 50)
    log.info("Total creators:      %d", total)
    log.info("India / International: %d / %d", india, intl)
    log.info("With email:          %d (%.0f%%)", with_email, 100 * with_email / max(total, 1))
    log.info("With Instagram:      %d (%.0f%%)", with_ig,    100 * with_ig    / max(total, 1))
    log.info("─" * 50)

    # ── Write Excel with formatting ──
    with pd.ExcelWriter(OUTPUT_FILE, engine="openpyxl") as writer:

        # Sheet 1: All creators
        df.to_excel(writer, sheet_name="All Creators", index=False)

        # Sheet 2: Email only
        df_email = df[df["email"] != ""]
        df_email.to_excel(writer, sheet_name="Has Email", index=False)

        # Sheet 3: Instagram only
        df_ig = df[df["instagram_handle"] != ""]
        df_ig.to_excel(writer, sheet_name="Has Instagram", index=False)

        # Sheet 4: Has both
        df_both = df[(df["email"] != "") & (df["instagram_handle"] != "")]
        df_both.to_excel(writer, sheet_name="Has Both", index=False)

        # Sheet 5: Per-niche summary
        summary = df.groupby("niche").agg(
            total_creators=("channel_id", "count"),
            india=("region_target", lambda x: (x == "India").sum()),
            international=("region_target", lambda x: (x == "International").sum()),
            with_email=("email", lambda x: (x != "").sum()),
            with_instagram=("instagram_handle", lambda x: (x != "").sum()),
            avg_subscribers=("subscribers", "mean"),
            max_subscribers=("subscribers", "max"),
        ).reset_index()
        summary["avg_subscribers"] = summary["avg_subscribers"].round(0).astype(int)
        summary.to_excel(writer, sheet_name="Niche Summary", index=False)

        # ── Auto-fit column widths ──
        for sheet_name in writer.sheets:
            ws = writer.sheets[sheet_name]
            for col in ws.columns:
                max_len = max((len(str(cell.value)) for cell in col if cell.value), default=10)
                ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 60)

    log.info("Saved to: %s", OUTPUT_FILE)
    print(f"\n✓ Done. File saved: {OUTPUT_FILE}")
    print(f"  {total} creators  |  {with_email} emails  |  {with_ig} Instagram handles")


if __name__ == "__main__":
    main()
