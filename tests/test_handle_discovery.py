"""
Tests for finding a creator's other accounts. No network: the About page, the web
search and the LLM are replaced with fakes.

    python -m pytest tests/test_handle_discovery.py -q
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.credit import handle_discovery as hd  # noqa: E402


def _setup(monkeypatch, about: str = "", search: dict | None = None, confirm=None, pick=None):
    searched_for = []

    async def fake_about(handle, timeout=15.0):
        return about

    async def fake_search(q, num=5, timeout=6.0):
        searched_for.append(q)
        for platform, results in (search or {}).items():
            if platform in q:
                return results
        return []

    async def fake_confirm(name, youtube_handle, platform, found, timeout=15.0):
        return confirm(platform, found) if confirm and found else None   # the real one returns None for no results

    async def fake_pick(name, platform, candidates, timeout=15.0):
        return pick(platform, candidates) if pick else candidates[0]

    monkeypatch.setattr(hd, "_about_page_blob", fake_about)
    monkeypatch.setattr(hd.serper_keys, "search", fake_search)
    monkeypatch.setattr(hd, "_llm_confirm", fake_confirm)
    monkeypatch.setattr(hd, "_llm_pick", fake_pick)
    return searched_for


def test_a_declared_link_wins_and_that_platform_is_not_searched(monkeypatch):
    searched = _setup(monkeypatch, about="https://www.instagram.com/realcreator/ https://example.com",
                      search={"instagram": [{"link": "https://instagram.com/fanpage_of_creator", "title": "Fan page"}]},
                      confirm=lambda p, found: found[0]["handle"])
    out = asyncio.run(hd.discover_handles("Real Creator", None, youtube_handle="@real"))
    assert out["handles"]["instagram"] == "realcreator" and out["source"]["instagram"] == "youtube_links"
    assert not any("instagram" in q for q in searched)            # no search where a link is declared


def test_a_searched_account_is_used_only_when_confirmed(monkeypatch):
    results = {"tiktok": [{"link": "https://www.tiktok.com/@some_stranger", "title": "random", "snippet": ""}]}
    _setup(monkeypatch, search=results, confirm=lambda p, found: None)          # nothing clearly theirs
    out = asyncio.run(hd.discover_handles("Real Creator", None, youtube_handle="@real"))
    assert out["handles"]["tiktok"] is None and out["source"]["tiktok"] is None
    assert out["candidates"]["tiktok"] == ["some_stranger"]                     # seen, but not used

    _setup(monkeypatch, search=results, confirm=lambda p, found: found[0]["handle"])
    out = asyncio.run(hd.discover_handles("Real Creator", None, youtube_handle="@real"))
    assert out["handles"]["tiktok"] == "some_stranger" and out["source"]["tiktok"] == "search"


def test_confirmation_sees_the_search_result_each_account_came_from(monkeypatch):
    seen = {}
    def confirm(platform, found):
        seen[platform] = found
        return None
    _setup(monkeypatch, search={"instagram": [{"link": "https://instagram.com/real.one", "title": "Real One (@real.one)",
                                               "snippet": "Official account of Real One"}]}, confirm=confirm)
    asyncio.run(hd.discover_handles("Real One", None, youtube_handle="@realone"))
    f = seen["instagram"][0]
    assert f["handle"] == "real.one" and "Official account" in f["result_snippet"] and f["result_title"]


def test_no_llm_means_no_guess(monkeypatch):
    # with the real _llm_confirm and no API key, a searched account is never used
    async def fake_about(handle, timeout=15.0): return ""
    async def fake_search(q, num=5, timeout=6.0): return [{"link": "https://instagram.com/whoever", "title": "x"}]
    monkeypatch.setattr(hd, "_about_page_blob", fake_about)
    monkeypatch.setattr(hd.serper_keys, "search", fake_search)
    monkeypatch.setattr(hd.settings, "openai_api_key", "")
    out = asyncio.run(hd.discover_handles("Someone", None, youtube_handle="@someone"))
    assert out["handles"] == {"instagram": None, "tiktok": None, "twitter": None}


def test_several_declared_links_are_chosen_among_themselves(monkeypatch):
    _setup(monkeypatch, about="https://instagram.com/creator_fund https://instagram.com/creator",
           pick=lambda p, cands: "creator")
    out = asyncio.run(hd.discover_handles("Creator", None, youtube_handle="@creator"))
    assert out["handles"]["instagram"] == "creator" and out["source"]["instagram"] == "youtube_links"


def test_description_links_count_as_declared(monkeypatch):
    _setup(monkeypatch, about="")
    out = asyncio.run(hd.discover_handles("C", "Follow me: https://x.com/creator_c", youtube_handle="@c"))
    assert out["handles"]["twitter"] == "creator_c" and out["source"]["twitter"] == "description"


def test_x_inside_another_domain_is_not_a_twitter_handle():
    found = hd.extract_social_handles("watch on https://www.netflix.com/browse and https://dropbox.com/s/abc")
    assert found["twitter"] is None
    assert hd.extract_social_handles("https://x.com/realhandle")["twitter"] == "realhandle"
    assert hd.extract_social_handles("https://twitter.com/realhandle")["twitter"] == "realhandle"
