"""Step 5: deeper analysis for SELECTED candidates only, built on what discovery already cached.

Only missing information is fetched: searches, threads and profiles already in the cache are reused."""
import logging
from typing import Callable, Dict, List, Optional

from . import skills as skills_mod
from .cache import SlackCache
from .discovery import FATAL, search_into_cache
from .initial_enrichment import apply_analysis, ensure_profile, apply_profile, own_messages
from .models import all_message_ids, touch
from .slack_client import SlackClient, SlackError

log = logging.getLogger("slack_talent")
THREAD_SKIP = {"channel_not_found", "not_in_channel", "thread_not_found", "is_archived", "missing_scope"}


def _thread_roots(cand: dict, cache: SlackCache) -> List[tuple]:
    seen, out = set(), []
    for m in own_messages(cand, cache):
        if m.get("thread_ts"):
            k = (m["channel_id"], m["thread_ts"])
            if k not in seen:
                seen.add(k)
                out.append(k)
    return out


def _analyse_thread(uid: str, key: str, thread_msgs: List[dict], groups: dict, min_chars: int) -> dict:
    root = next((m for m in thread_msgs if m["ts"] == m.get("thread_ts") or not m.get("thread_ts")), None) or (thread_msgs[0] if thread_msgs else {})
    mine = [m for m in thread_msgs if m["user_id"] == uid and m["id"] != root.get("id")]
    subst = [m for m in mine if skills_mod.is_substantive(m["text"], min_chars)]
    found = sorted({t for m in mine for ts in skills_mod.match_message(m["text"], groups).values() for t in ts})
    return {"thread": key, "root_author": root.get("user_id", ""), "participants": len({m["user_id"] for m in thread_msgs}),
            "replies_by_candidate": len(mine), "substantive_replies": len(subst), "skills_in_replies": found,
            "helped_others": bool(subst) and root.get("user_id") != uid}


def deep_enrich(client: SlackClient, cache: SlackCache, candidates: Dict[str, dict], user_ids: List[str],
                jd_terms: dict, settings: dict, progress: Optional[Callable] = None,
                summarizer: Optional[Callable] = None) -> dict:
    """Enrich the chosen candidates in place. Returns a report of what was fetched vs reused."""
    e = settings["enrichment"]
    groups = skills_mod.jd_skill_terms(jd_terms)
    all_terms = [t for ts in groups.values() for t in ts]
    calls0 = client.api_calls
    report = {"candidates": 0, "searches_run": 0, "searches_reused": 0, "threads_fetched": 0,
              "threads_reused": 0, "threads_failed": 0, "new_messages": 0, "errors": []}
    threads_blocked = False

    for n, uid in enumerate(user_ids):
        cand = candidates[uid]
        if progress:
            progress(n / max(1, len(user_ids)), f"Deep enrichment: {cand['name']}")
        before = len(cache.messages)
        if not cache.profiles.get(uid):                       # normally cached already from discovery
            try:
                apply_profile(cand, ensure_profile(client, cache, uid))
            except SlackError as exc:
                report["errors"].append(f"profile {uid}: {exc.code}")

        # (a) more of this person's messages: one search per JD term not searched yet
        todo = [t for t in all_terms if t not in cand["searched_terms"]][: e["max_search_terms_per_candidate"]]
        for term in todo:
            if len(cand["additional_message_ids"]) >= e["max_extra_messages_per_candidate"]:
                break
            try:
                ids, reused = search_into_cache(client, cache, term, settings, modifiers=f"from:<@{uid}>", max_pages=1)
            except SlackError as exc:
                report["errors"].append(f"{uid} / {term}: {exc.code}")
                if exc.code in FATAL:
                    cache.save()
                    raise
                continue
            report["searches_reused" if reused else "searches_run"] += 1
            cand["searched_terms"].append(term)
            known = set(all_message_ids(cand))
            for m in cache.get(ids):
                if m["user_id"] == uid and m["id"] not in known:    # search may ignore the author filter: check
                    cand["additional_message_ids"].append(m["id"])

        # (b) thread context for messages that live in threads
        roots = _thread_roots(cand, cache)[: e["max_threads_per_candidate"]]
        for ch, tts in roots:
            key = cache.thread_key(ch, tts)
            if key not in cand["thread_keys"]:
                cand["thread_keys"].append(key)
            cached = cache.get_thread(ch, tts)
            if cached is not None:
                report["threads_reused"] += 1
                ids = cached["message_ids"]
            elif threads_blocked:
                continue
            else:
                try:
                    msgs = client.thread_replies(ch, tts, e["replies_page_size"])
                except SlackError as exc:
                    report["threads_failed"] += 1
                    cand["thread_errors"][key] = exc.code
                    cache.put_thread(ch, tts, [], error=exc.code)
                    if exc.code in FATAL or exc.code == "ratelimited":
                        threads_blocked = True
                        report["errors"].append(f"threads stopped: {exc.code}")
                    elif exc.code not in THREAD_SKIP:
                        report["errors"].append(f"{key}: {exc.code}")
                    continue
                ids = cache.add_messages(msgs)
                cache.put_thread(ch, tts, ids)
                report["threads_fetched"] += 1
            known = set(all_message_ids(cand))
            for m in cache.get(ids):
                if m["user_id"] == uid and m["id"] not in known:
                    cand["additional_message_ids"].append(m["id"])
            cand["thread_analysis"][key] = _analyse_thread(uid, key, cache.get(ids), groups, e["substantive_min_chars"])
        cand["helpful_threads"] = sum(1 for t in cand["thread_analysis"].values() if t["helped_others"])

        # (c) recompute from everything we now hold; the initial score is kept for comparison
        cand["enrichment_status"] = "deep"
        apply_analysis(cand, cache, jd_terms, settings, "final")
        report["new_messages"] += len(cache.messages) - before
        if summarizer:                                          # optional; stored apart from rule-based fields
            try:
                cand["ai_analysis"] = summarizer(cand, own_messages(cand, cache))
            except Exception as exc:                            # never lose the enrichment over a summary
                report["errors"].append(f"AI summary {uid}: {exc}")
        touch(cand)
        report["candidates"] += 1
        cache.save()

    report["api_calls"] = client.api_calls - calls0
    report["cache"] = cache.stats()
    if progress:
        progress(1.0, "Deep enrichment finished")
    return report
