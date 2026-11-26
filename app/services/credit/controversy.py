"""
Controversy / reputation check via Serper web search.

A creator's income can collapse after a scandal, so reputation is a real credit
signal. This searches the open web for controversy around the creator and counts
distinct negative hits — deterministic (count of matching results), not an LLM
judgment, so the score stays reproducible.

Honest limits: this is a web-search heuristic, not a verified legal/ground-truth
check. It can miss things or over-flag a common name; it feeds the reputation
pillar as a signal, not a verdict.
"""

from __future__ import annotations

from app.services.credit import serper_keys

# Only SEVERE, repayment-relevant signals count — things that can actually crash
# a creator's income or indicate real wrongdoing. Soft noise (a video getting
# dislikes, generic "backlash", an apology) is deliberately excluded so clean
# creators are not penalised by a biased search query.
_SEVERE_TERMS = (
    "fraud", "lawsuit", "sued", "arrested", "guilty", "convicted", "scandal",
    "allegations", "accused of", "banned", "indicted", "charged with",
)
_QUERY_SUFFIX = " (fraud OR lawsuit OR sued OR arrested OR guilty OR convicted OR scandal OR banned)"


def _name_in(text: str, name: str) -> bool:
    # require at least one distinctive name token in the result, to avoid
    # counting unrelated results the search surfaced.
    toks = [t for t in name.lower().split() if len(t) > 2]
    return any(t in text for t in toks) if toks else False


async def check_controversy(creator_name: str, timeout: float = 6.0) -> dict:
    """
    Returns {controversy_count, risk_flags, sources, checked}. Degrades to
    checked=False (no penalty) if no key or the request fails — never raises,
    never hangs (hard timeout).
    """
    if not creator_name or serper_keys.count() == 0:
        return {"controversy_count": 0, "risk_flags": [], "sources": [], "checked": False}

    organic = await serper_keys.search(f'"{creator_name}"{_QUERY_SUFFIX}', num=10, timeout=timeout)
    if organic is None:
        return {"controversy_count": 0, "risk_flags": [], "sources": [], "checked": False}

    hits = []
    for r in organic:
        title = (r.get("title", "") or "").lower()
        link = (r.get("link", "") or "").lower()
        # SEVERE term must appear in the TITLE, and the creator's name must be
        # in the title or URL — precision over recall, to avoid false flags.
        matched = [t for t in _SEVERE_TERMS if t in title]
        if matched and (_name_in(title, creator_name) or _name_in(link, creator_name)):
            hits.append({"title": r.get("title"), "link": r.get("link"), "matched": matched[0]})

    count = min(3, len(hits))                       # cap influence at 3
    risk_flags = [f"{h['matched']} — {h['title']}" for h in hits[:3]]
    return {
        "controversy_count": count,
        "risk_flags": risk_flags,
        "sources": hits[:5],
        "checked": True,
    }
