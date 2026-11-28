"""
Tests for the input signals around the engine (controversy, estimate scope).
No network: the web search and the LLM reading are replaced with fakes.

    python -m pytest tests/test_signals.py -q
"""

from __future__ import annotations

import asyncio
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
    assert s == {"covers": "youtube_only", "main_income_elsewhere": False, "reasons": []}
