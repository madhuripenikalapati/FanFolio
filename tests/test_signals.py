"""
Tests for the input signals around the engine (controversy, estimate scope).
No network: the web search and the LLM reading are replaced with fakes.

    python -m pytest tests/test_signals.py -q
"""

from __future__ import annotations

import asyncio

import pytest
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.credit import controversy  # noqa: E402
from app.services.credit.multi_platform import estimate_scope  # noqa: E402

RESULTS = [
    {"title": "Singer Mangli Money Fraud Issue | Anchor Sreemukhi", "snippet": "Anchor Sreemukhi reacts...", "link": "a"},
    {"title": "Sreemukhi wins nine awards", "snippet": "...", "link": "b"},
]


def _run(monkeypatch, results, flagged):
    async def fake_search(q, num=10, timeout=6.0):
        return results
    async def fake_judge(name, res, timeout):
        return flagged
    monkeypatch.setattr(controversy.serper_keys, "count", lambda: 1)
    monkeypatch.setattr(controversy.serper_keys, "search", fake_search)
    monkeypatch.setattr(controversy, "_judge", fake_judge)
    return asyncio.run(controversy.check_controversy("Sreemukhi"))


def test_being_named_next_to_someone_elses_case_is_not_a_flag(monkeypatch):
    # the headline contains "fraud" and the creator's name, but the reading says it isn't about her
    out = _run(monkeypatch, RESULTS, flagged=[])
    assert out == {"controversy_count": 0, "risk_flags": [], "sources": [], "checked": True}


def test_creators_own_case_is_flagged(monkeypatch):
    out = _run(monkeypatch, RESULTS, flagged=[{"title": "X charged with fraud", "link": "c", "issue": "charged with investor fraud"}])
    assert out["controversy_count"] == 1 and out["checked"] is True
    assert out["risk_flags"] == ["charged with investor fraud — X charged with fraud"]


def test_no_word_matching_fallback_when_reading_unavailable(monkeypatch):
    out = _run(monkeypatch, RESULTS, flagged=None)        # LLM unavailable
    assert out["controversy_count"] == 0 and out["checked"] is False


def test_search_unavailable_is_unchecked_not_clean(monkeypatch):
    out = _run(monkeypatch, None, flagged=[])
    assert out["checked"] is False


# ── what the income estimate covers ──────────────────────────────────────────

def test_scope_flags_larger_audience_elsewhere():
    s = estimate_scope({"youtube": 1_290_000, "instagram": 5_004_050}, "youtube_first", None)
    assert s["main_income_elsewhere"] is True and "Instagram" in s["reasons"][0]


def test_scope_flags_public_figures():
    s = estimate_scope({"youtube": 1_290_000}, "media_personality", "TV presenter and actress")
    assert s["main_income_elsewhere"] is True and s["reasons"] == ["TV presenter and actress"]


def test_scope_youtube_first_creator_is_covered():
    s = estimate_scope({"youtube": 5_000_000, "instagram": 300_000}, "youtube_first", "x")
    assert s == {"covers": "youtube_only", "priced_platforms": ["youtube"],
                 "main_income_elsewhere": False, "reasons": []}


def test_scope_instagram_audience_is_covered_once_instagram_is_priced():
    aud = {"youtube": 1_290_000, "instagram": 5_004_050}
    s = estimate_scope(aud, "instagram_first", "x", priced=["youtube", "instagram"])
    assert s["main_income_elsewhere"] is False and s["covers"] == "youtube_and_instagram"
    # a TV presenter still earns mainly outside her own channels
    s2 = estimate_scope(aud, "media_personality", "TV presenter", priced=["youtube", "instagram"])
    assert s2["main_income_elsewhere"] is True and s2["reasons"] == ["TV presenter"]


# ── Instagram brand activity ─────────────────────────────────────────────────

from datetime import datetime, timedelta, timezone  # noqa: E402

from app.services.credit import instagram_signals as igs  # noqa: E402

IG_NOW = datetime(2026, 11, 28, tzinfo=timezone.utc)


def _post(days_ago: float, plays: int = 0, likes: int = 1000, caption: str = "", **extra) -> dict:
    return {"timestamp": (IG_NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "videoPlayCount": plays or None, "likesCount": likes, "caption": caption, **extra}


def test_observe_rates_come_from_the_sample_window():
    posts = [_post(d, plays=1_000_000) for d in (1, 10, 20, 30, 40, 60)]          # 6 posts in 60 days
    o = igs.observe(posts, {0: "A", 2: "B", 5: "A"}, IG_NOW)                      # 3 judged paid
    assert o["available"] and o["window_days"] == 60.0
    assert o["posts_per_month"] == 3.0 and o["sponsored_per_month"] == 1.5
    assert o["sponsored_seen"] == 3 and o["brands"] == ["A", "B"]
    assert o["views_per_sponsored_post"] == 1_000_000


def test_observe_uses_all_reels_when_few_sponsored_have_plays_and_likes_as_last_resort():
    posts = [_post(1, plays=400_000), _post(5, plays=800_000), _post(9, plays=600_000), _post(20, likes=50_000)]
    o = igs.observe(posts, {3: "Brand"}, IG_NOW)                                  # the paid post is a photo
    assert o["views_per_sponsored_post"] == 600_000 and "recent reels" in o["views_basis"]
    photos = [_post(d, likes=20_000) for d in (1, 5, 9)]
    o2 = igs.observe(photos, {0: "Brand"}, IG_NOW)
    assert o2["views_per_sponsored_post"] == 200_000 and "likes" in o2["views_basis"]


def test_too_few_posts_is_unavailable():
    assert igs.observe([_post(1), _post(2)], {}, IG_NOW)["available"] is False


def test_activity_counts_instagram_label_and_ignores_pinned(monkeypatch):
    posts = [_post(1, plays=500_000), _post(3, plays=500_000, paidPartnership=True),
             _post(8, plays=500_000), _post(900, plays=9_000_000, isPinned=True)]
    async def fake_read(creator, ps, timeout):
        assert len(ps) == 3                       # the pinned post is dropped before reading
        return {0: "ShopX"}
    monkeypatch.setattr(igs, "_read_posts", fake_read)
    o = asyncio.run(igs.instagram_brand_activity({"recent_media": posts}, "X", now=IG_NOW))
    assert o["sponsored_seen"] == 2 and o["window_days"] == 8.0


def test_activity_unavailable_when_posts_cannot_be_read(monkeypatch):
    async def fake_read(creator, ps, timeout):
        return None
    monkeypatch.setattr(igs, "_read_posts", fake_read)
    posts = [_post(d, plays=1) for d in (1, 2, 3)]
    assert asyncio.run(igs.instagram_brand_activity({"recent_media": posts}, "X", now=IG_NOW))["available"] is False


def _fake_reader(monkeypatch, kinds: list):
    """Each post is read on its own: answer by position in the list given."""
    calls = []
    async def fake_one(client, key, creator, post):
        calls.append(post["caption"])
        return kinds[int(post["caption"])]
    monkeypatch.setattr(igs.settings, "openai_api_key", "test-key")
    monkeypatch.setattr(igs, "_read_one", fake_one)
    return calls


def test_each_post_is_read_on_its_own(monkeypatch):
    kinds = [("paid", "ShopX"), ("credit", ""), ("personal", ""), ("paid", "CafeY"), ("own_work", "")]
    calls = _fake_reader(monkeypatch, kinds)
    posts = [_post(d, caption=str(i)) for i, d in enumerate((1, 2, 3, 4, 5))]
    paid = asyncio.run(igs._read_posts("X", posts, 5))
    assert paid == {0: "ShopX", 3: "CafeY"} and sorted(calls) == ["0", "1", "2", "3", "4"]   # one call per post


def test_a_posts_answer_does_not_depend_on_its_neighbours(monkeypatch):
    kinds = [("paid", "A"), ("personal", ""), ("paid", "B"), ("credit", ""), ("personal", "")]
    _fake_reader(monkeypatch, kinds)
    posts = [_post(d, caption=str(i)) for i, d in enumerate((1, 2, 3, 4, 5))]
    full = asyncio.run(igs._read_posts("X", posts, 5))
    shifted = asyncio.run(igs._read_posts("X", posts[1:], 5))        # the sample moves by one post
    assert {posts[i]["caption"] for i in full} - {"0"} == {posts[1:][i]["caption"] for i in shifted}


def test_count_is_not_trusted_when_too_few_posts_were_read(monkeypatch):
    _fake_reader(monkeypatch, [("paid", "A"), None, None, ("personal", ""), None])   # 2 of 5 read
    posts = [_post(d, caption=str(i)) for i, d in enumerate((1, 2, 3, 4, 5))]
    assert asyncio.run(igs._read_posts("X", posts, 5)) is None


def test_one_failed_read_does_not_sink_the_rest(monkeypatch):
    _fake_reader(monkeypatch, [("paid", "A"), ("personal", ""), ("paid", "B"), ("credit", ""), None,
                               ("personal", ""), ("personal", ""), ("personal", ""), ("personal", ""), ("personal", "")])
    posts = [_post(d, caption=str(i)) for i, d in enumerate(range(1, 11))]
    assert asyncio.run(igs._read_posts("X", posts, 5)) == {0: "A", 2: "B"}             # 9 of 10 read


# ── data provider out of credit is reported as its own reason ────────────────

from app.services.collectors import apify as apify_mod  # noqa: E402


def test_instagram_out_of_credit_is_not_reported_as_a_timeout(monkeypatch):
    async def refuse(client, actor_id, input_data):
        raise apify_mod.ApifyOutOfCredit("refused")
    monkeypatch.setattr(apify_mod.settings, "apify_api_key", "test")
    monkeypatch.setattr(apify_mod, "_run_actor", refuse)
    out = asyncio.run(apify_mod.collect_instagram("someone"))
    assert out["reason"] == "out_of_credit" and "error" in out
    light = asyncio.run(apify_mod.collect_instagram_light("someone"))
    assert light["reason"] == "out_of_credit"


def test_instagram_slow_read_is_reported_as_timeout(monkeypatch):
    async def fail(client, actor_id, input_data):
        raise RuntimeError("network")
    monkeypatch.setattr(apify_mod.settings, "apify_api_key", "test")
    monkeypatch.setattr(apify_mod, "_run_actor", fail)
    assert asyncio.run(apify_mod.collect_instagram("someone"))["reason"] == "timeout"


# ── token pool: a refused token rests; concurrent refusals don't wrap back to it ──

from app.services.collectors import apify_keys as keys_mod  # noqa: E402


def _pool(monkeypatch, tokens):
    monkeypatch.setattr(keys_mod, "_KEYS", list(tokens))
    monkeypatch.setattr(keys_mod, "_resting", {})


def test_two_concurrent_refusals_do_not_wrap_back_to_the_empty_token(monkeypatch):
    _pool(monkeypatch, ["empty", "good"])
    first = keys_mod.current()
    keys_mod.rest(first); keys_mod.rest(first)          # two runs refused on the same token at once
    assert keys_mod.current() == "good" and keys_mod.available() == 1


def test_all_tokens_refused_means_out_of_credit(monkeypatch):
    _pool(monkeypatch, ["a", "b"])
    used = []

    class Resp:
        status_code = 403
        def json(self): return {}
        def raise_for_status(self): pass

    class Client:
        async def post(self, url, params=None, json=None, timeout=None):
            used.append(params["token"]); return Resp()

    with pytest.raises(apify_mod.ApifyOutOfCredit):
        asyncio.run(apify_mod._run_actor(Client(), "x/y", {}))
    assert used == ["a", "b"] and keys_mod.available() == 0


def test_run_moves_to_the_next_token_and_succeeds(monkeypatch):
    _pool(monkeypatch, ["empty", "good"])

    class Resp:
        def __init__(self, code): self.status_code = code
        def json(self): return [{"ok": True}]
        def raise_for_status(self): pass

    class Client:
        async def post(self, url, params=None, json=None, timeout=None):
            return Resp(403 if params["token"] == "empty" else 200)

    assert asyncio.run(apify_mod._run_actor(Client(), "x/y", {})) == [{"ok": True}]
    assert keys_mod.current() == "good"                  # later runs skip the empty token
