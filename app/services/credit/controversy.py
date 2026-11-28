"""
Controversy / reputation check via web search + an LLM reading of the results.

A creator's income can collapse after a scandal, so reputation is a real credit
signal. This searches the open web for serious allegations around the creator.

WHO the story is about matters more than which words appear. Matching words like
"fraud" in a headline flagged creators who merely hosted, interviewed or were named
alongside someone else's case (e.g. "Singer X Money Fraud Issue | Anchor Y" flagged
Y). So the LLM reads each result and answers one narrow question: is THIS creator
personally the one accused of serious wrongdoing? It supplies an input (a count);
the score arithmetic stays in the engine.

Honest limits: a web-search signal, not a legal check. It can miss things. If the
search or the LLM is unavailable it returns checked=False and no penalty — it never
falls back to word matching, because a false accusation is worse than a miss.
"""

from __future__ import annotations

import json

import httpx

from app.core.config import settings
from app.services.credit import serper_keys

_QUERY_SUFFIX = " (fraud OR lawsuit OR sued OR arrested OR guilty OR convicted OR scandal OR banned)"
_UNCHECKED = {"controversy_count": 0, "risk_flags": [], "sources": [], "checked": False}

_SYSTEM = (
    "You screen web search results about a named creator for a LENDER, who cares only about "
    "things that bear on REPAYING A LOAN. Flag a result only if it reports that THIS creator "
    "is PERSONALLY the one involved in one of:\n"
    "  (a) financial dishonesty — fraud, cheating, a scam, unpaid debts, tax evasion;\n"
    "  (b) a serious crime — arrested, charged or convicted;\n"
    "  (c) loss of their livelihood — banned or removed from a platform, dropped by sponsors "
    "or broadcasters over a scandal of their own making.\n"
    "Do NOT flag: results where the creator is only mentioned, tagged, quoted, hosting, "
    "interviewing, reporting or commenting on SOMEONE ELSE's case; where they are the victim "
    "or complainant; a different person with a similar name; complaints or cases about "
    "offensive jokes, remarks, hurt sentiments or defamation spats; content or copyright "
    "disputes; gossip, criticism, trolling, a film/show plot, or an unsupported rumour. "
    "When unsure, do not flag.\n"
    'Return STRICT JSON: {"flagged": [{"index": int, "issue": str (max 12 words, what '
    "the creator is accused of)}]}. Use the result's index. Empty list if none."
)


async def _judge(creator_name: str, results: list[dict], timeout: float) -> list[dict] | None:
    """Which results are about the creator's OWN serious wrongdoing. None if unavailable."""
    key = (settings.openai_api_key or "").strip()
    if not key:
        return None
    payload = {"creator": creator_name,
               "results": [{"index": i, "title": r.get("title", ""), "snippet": r.get("snippet", "")}
                           for i, r in enumerate(results)]}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": settings.openai_model or "gpt-4o-mini",
                      "messages": [{"role": "system", "content": _SYSTEM},
                                   {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                      "response_format": {"type": "json_object"},
                      "temperature": 0, "max_tokens": 300},
            )
        if resp.status_code != 200:
            return None
        flagged = json.loads(resp.json()["choices"][0]["message"]["content"]).get("flagged") or []
    except Exception:
        return None
    out = []
    for f in flagged:
        try:
            i = int(f.get("index"))
        except (TypeError, ValueError, AttributeError):
            continue
        if 0 <= i < len(results):
            out.append({"title": results[i].get("title"), "link": results[i].get("link"),
                        "issue": str(f.get("issue") or "").strip()})
    return out


async def check_controversy(creator_name: str, timeout: float = 6.0, judge_timeout: float = 12.0) -> dict:
    """
    Returns {controversy_count, risk_flags, sources, checked}. Degrades to
    checked=False (no penalty) if the search or the reading is unavailable —
    never raises, never hangs (hard timeouts).
    """
    if not creator_name or serper_keys.count() == 0:
        return dict(_UNCHECKED)

    organic = await serper_keys.search(f'"{creator_name}"{_QUERY_SUFFIX}', num=10, timeout=timeout)
    if organic is None:
        return dict(_UNCHECKED)
    if not organic:
        return {"controversy_count": 0, "risk_flags": [], "sources": [], "checked": True}

    hits = await _judge(creator_name, organic, judge_timeout)
    if hits is None:
        return dict(_UNCHECKED)

    return {
        "controversy_count": min(3, len(hits)),          # cap influence at 3
        "risk_flags": [f"{h['issue']} — {h['title']}" if h["issue"] else h["title"] for h in hits[:3]],
        "sources": hits[:5],
        "checked": True,
    }
