"""
YouTube transcript sampling — to catch verbal sponsor reads.

Sponsors on podcasts/long videos are SPOKEN ("this episode is brought to you
by…"), not written in metadata. Auto-captions expose that. We sample the start
of a video (where reads usually are) plus any lines containing sponsor cues, and
hand that to the LLM — much smaller and cheaper than a full 3-hour transcript.

Best-effort: not every video has captions, and the library is an unofficial
scraper that can be rate-limited, so every call degrades to "" on failure.
"""

from __future__ import annotations

import asyncio

_SPONSOR_CUES = ("sponsor", "sponsored", "brought to you", "use code", "promo code",
                 "discount", "check out", "download", "sign up", "link in", "thanks to",
                 "partner", "today's video", "this episode")


def _fetch_sync(video_id: str, head_chars: int, cue_lines: int) -> str:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
        fetched = YouTubeTranscriptApi().fetch(
            video_id, languages=["en", "en-US", "en-IN", "hi", "te", "ta"])
        segs = [s.text.strip() for s in fetched if s.text.strip()]
    except Exception:
        return ""
    if not segs:
        return ""
    full = " ".join(segs)
    head = full[:head_chars]                                   # intro (reads live here)
    cues = [s for s in segs if any(c in s.lower() for c in _SPONSOR_CUES)][:cue_lines]
    extra = " … ".join(cues)
    return (head + (" … SPONSOR-CUE LINES: " + extra if extra else ""))[: head_chars + 1500]


async def transcript_sample(video_id: str, head_chars: int = 3500, cue_lines: int = 12) -> str:
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_fetch_sync, video_id, head_chars, cue_lines), timeout=18)
    except Exception:
        return ""


async def sample_many(video_ids: list[str], limit: int = 3) -> list[str]:
    """Transcript samples for up to `limit` videos, in parallel."""
    ids = [v for v in video_ids if v][:limit]
    if not ids:
        return []
    results = await asyncio.gather(*(transcript_sample(v) for v in ids))
    return [r for r in results if r]
