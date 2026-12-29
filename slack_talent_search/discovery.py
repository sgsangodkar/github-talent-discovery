"""Step 3: Slack discovery + initial enrichment in ONE pass.

Every search result and every profile goes into the cache once; candidates are built from that cache,
so nothing is fetched twice and deep enrichment can start from what is already known."""
import hashlib
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple

from . import skills as skills_mod
from .cache import SlackCache
from .initial_enrichment import apply_analysis, apply_profile, ensure_profile
from .models import merge_candidates, new_candidate, touch
from .slack_client import SlackClient, SlackError

log = logging.getLogger("slack_talent")
FATAL = {"invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive", "missing_scope"}


# ---------------------------------------------------------------- queries
def _q(term: str) -> str:
    return f'"{term}"' if " " in term else term


def build_queries(jd_terms: dict, max_queries: int = 15) -> List[str]:
    """Slack search queries from the JD terms: single skills (groups interleaved), code snippets,
    and a few pairs of skills from the same group (Slack ANDs words, so pairs find real discussions)."""
    groups = skills_mod.jd_skill_terms(jd_terms)
    queues = [list(t) for t in groups.values()]
    singles = []
    while any(queues):
        for q in queues:
            if q:
                t = q.pop(0)
                if t.lower() not in [x.lower() for x in singles]:
                    singles.append(t)
    out = [_q(t) for t in singles]
    out += [f'"{s}"' for s in jd_terms.get("code_snippets", [])]
    for terms in groups.values():
        for a, b in zip(terms, terms[1:]):
            out.append(f"{_q(a)} {_q(b)}")
    seen, uniq = set(), []
    for q in out:
        if q.lower() not in seen:
            seen.add(q.lower())
            uniq.append(q)
    return uniq[:max_queries]


def after_date(days_back: int) -> str:
    return (date.today() - timedelta(days=int(days_back))).isoformat()


def query_key(backend: str, query: str, channel_types: list, after: str, pages: int, modifiers: str = "") -> str:
    raw = "|".join([backend, query.lower(), ",".join(sorted(channel_types)), after, str(pages), modifiers])
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def search_into_cache(client: SlackClient, cache: SlackCache, query: str, settings: dict,
                      modifiers: str = "", max_pages: Optional[int] = None,
                      refresh: bool = False) -> Tuple[List[str], bool]:
    """Run one search (or reuse a saved one). Messages go into the cache. Returns (ids, reused)."""
    s = settings["search"]
    pages = max_pages or s["max_pages_per_query"]
    after = after_date(s["days_back"])
    key = query_key(s["backend"], query, s["channel_types"], after, pages, modifiers)
    if not refresh:
        ids = cache.fresh_query(key, s["query_cache_hours"])
        if ids is not None:
            return ids, True
    after_ts = int(datetime.strptime(after, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    ids: List[str] = []
    for page_msgs in client.iter_search(s["backend"], query, max_pages=pages, channel_types=s["channel_types"],
                                        after_ts=after_ts, after_date=after, modifiers=modifiers,
                                        include_bots=s["include_bots"]):
        ids += cache.add_messages(page_msgs)
    cache.put_query(key, ids)
    return ids, False


# ---------------------------------------------------------------- the combined step
def run_discovery(client: SlackClient, cache: SlackCache, queries: List[str], jd_terms: dict, settings: dict,
                  candidates: Optional[Dict[str, dict]] = None, progress: Optional[Callable] = None,
                  refresh: bool = False) -> Tuple[Dict[str, dict], dict]:
    """Search -> group by author -> profiles -> skills/evidence -> initial score. Returns (candidates, report)."""
    s, e = settings["search"], settings["enrichment"]
    candidates = candidates if candidates is not None else {}
    calls0 = client.api_calls
    report = {"queries": len(queries), "queries_reused": 0, "messages": 0, "authors": 0,
              "profiles_fetched": 0, "profiles_reused": 0, "profiles_skipped": 0, "bots_or_deleted": 0, "errors": [], "per_query": []}

    per_user: Dict[str, dict] = {}
    for i, q in enumerate(queries):
        if progress:
            progress(i / max(1, len(queries)) * 0.6, f"Searching Slack: {q}")
        try:
            ids, reused = search_into_cache(client, cache, q, settings, refresh=refresh)
        except SlackError as exc:
            report["errors"].append(f"{q}: {exc.code}")
            if exc.code in FATAL:
                cache.save()
                raise
            continue
        report["queries_reused"] += int(reused)
        report["per_query"].append({"query": q, "messages": len(ids), "from_saved_search": reused})
        for m in cache.get(ids):
            if m["is_bot"] and not s["include_bots"]:
                continue
            rec = per_user.setdefault(m["user_id"], {"ids": [], "queries": []})
            if m["id"] not in rec["ids"]:
                rec["ids"].append(m["id"])
            if q not in rec["queries"]:
                rec["queries"].append(q)
        report["messages"] += len(ids)
    cache.save()

    incoming = {}
    for uid, rec in per_user.items():
        c = new_candidate(uid)
        c["matched_message_ids"], c["matched_queries"] = rec["ids"], rec["queries"]
        touch(c)
        incoming[uid] = c
    merge_candidates(candidates, incoming)
    report["authors"] = len(incoming)

    # Rank by what the messages say, so the profile budget goes to the most relevant authors first.
    for c in candidates.values():
        apply_analysis(c, cache, jd_terms, settings, "initial")
    order = sorted(candidates.values(), key=lambda c: (len(c["extracted_skills"]), len(c["substantive_ids"])), reverse=True)
    budget = int(e["max_users"])
    for n, c in enumerate(order):
        if progress:
            progress(0.6 + 0.4 * n / max(1, len(order)), f"Profile {n + 1}/{len(order)}")
        uid = c["slack_user_id"]
        had = uid in cache.profiles
        if not had and budget <= 0:
            report["profiles_skipped"] += 1
            continue
        try:
            prof = ensure_profile(client, cache, uid)
        except SlackError as exc:
            report["errors"].append(f"profile {uid}: {exc.code}")
            cache.save()
            raise
        if had:
            report["profiles_reused"] += 1
        elif prof:
            budget -= 1
            report["profiles_fetched"] += 1
        apply_profile(c, prof)
        if prof and (prof.get("is_bot") or prof.get("deleted")):
            c["_drop"] = True
    for uid in [u for u, c in candidates.items() if c.pop("_drop", False)]:
        del candidates[uid]
        report["bots_or_deleted"] += 1
    for c in candidates.values():                      # titles are known now: score again
        apply_analysis(c, cache, jd_terms, settings, "initial")
    cache.save()
    report["api_calls"] = client.api_calls - calls0
    report["cache"] = cache.stats()
    if progress:
        progress(1.0, "Discovery and initial enrichment finished")
    return candidates, report
