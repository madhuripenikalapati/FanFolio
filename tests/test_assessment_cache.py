"""
Tests for the finished-assessment store. No network.

    python -m pytest tests/test_assessment_cache.py -q
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.credit import assessment_cache as ac  # noqa: E402


@pytest.fixture(autouse=True)
def _empty():
    ac.clear()
    yield
    ac.clear()


def _counter(result=None, delay: float = 0.0):
    calls = {"n": 0}
    async def compute():
        calls["n"] += 1
        if delay:
            await asyncio.sleep(delay)
        return dict(result or {"v": calls["n"]})
    return compute, calls


def test_second_request_is_served_from_the_store():
    async def go():
        compute, calls = _counter()
        r1, at1, s1 = await ac.get_or_compute("k", compute)
        r2, at2, s2 = await ac.get_or_compute("k", compute)
        return calls["n"], s1, s2, r1 == r2, at1 == at2
    assert asyncio.run(go()) == (1, False, True, True, True)


def test_refresh_runs_again_and_replaces_the_stored_result():
    async def go():
        compute, calls = _counter()
        await ac.get_or_compute("k", compute)
        r2, _, s2 = await ac.get_or_compute("k", compute, refresh=True)
        r3, _, s3 = await ac.get_or_compute("k", compute)
        return calls["n"], s2, s3, r2 == r3 == {"v": 2}
    assert asyncio.run(go()) == (2, False, True, True)


def test_expires_after_ttl():
    async def go():
        now = {"t": 1000.0}
        compute, calls = _counter()
        await ac.get_or_compute("k", compute, clock=lambda: now["t"])
        now["t"] += ac.TTL_SECONDS + 1
        _, _, served = await ac.get_or_compute("k", compute, clock=lambda: now["t"])
        return calls["n"], served
    assert asyncio.run(go()) == (2, False)


def test_incomplete_result_is_returned_but_not_stored():
    async def go():
        compute, calls = _counter()
        r1, _, _ = await ac.get_or_compute("k", compute, is_complete=lambda r: False)
        _, _, served = await ac.get_or_compute("k", compute)
        return r1, calls["n"], served
    assert asyncio.run(go()) == ({"v": 1}, 2, False)


def test_identical_requests_in_flight_share_one_run():
    async def go():
        compute, calls = _counter(delay=0.05)
        a, b = await asyncio.gather(ac.get_or_compute("k", compute), ac.get_or_compute("k", compute))
        return calls["n"], a[0] == b[0]
    assert asyncio.run(go()) == (1, True)


def test_errors_propagate_and_are_not_stored():
    async def go():
        async def boom():
            raise ValueError("no such channel")
        with pytest.raises(ValueError):
            await ac.get_or_compute("k", boom)
        compute, calls = _counter()
        _, _, served = await ac.get_or_compute("k", compute)
        return calls["n"], served
    assert asyncio.run(go()) == (1, False)


def test_key_ignores_case_at_sign_and_spaces():
    assert ac.make_key("@VarunMayya ", None, True) == ac.make_key("varunmayya", None, True)
    assert ac.make_key("@a", None, True) != ac.make_key("@a", None, False)
