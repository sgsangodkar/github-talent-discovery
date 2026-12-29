"""The candidate profile that travels through the whole pipeline. Keyed by Slack user ID.

Raw evidence (message text, threads) lives in the cache; the candidate stores message IDs only, so
evidence is shared, never duplicated, and analysis (scores, skills) is clearly separate from raw data."""
from datetime import datetime, timezone
from typing import Dict


def new_candidate(user_id: str) -> dict:
    return {
        "slack_user_id": user_id,
        "name": user_id, "title": "", "profile": {},
        # discovery evidence (IDs into the cache)
        "matched_message_ids": [], "matched_queries": [], "relevant_channels": {},   # {channel_id: name}
        "matched_keywords": [],
        # initial enrichment (derived by rules, not AI)
        "extracted_skills": [], "skill_evidence": {}, "discussion_topics": [],
        "substantive_ids": [], "initial_score": 0.0, "initial_breakdown": {},
        # deep enrichment
        "additional_message_ids": [], "searched_terms": [], "thread_keys": [], "thread_errors": {},
        "thread_analysis": {}, "helpful_threads": 0,
        "final_score": None, "final_breakdown": {},
        "ai_analysis": {},               # optional, clearly separate from the rule-based fields above
        "enrichment_status": "initial",  # initial | deep
        "updated_at": "",
    }


def touch(cand: dict) -> None:
    cand["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")


def all_message_ids(cand: dict) -> list:
    """Every message id we hold for this person, matched first, without duplicates."""
    seen, out = set(), []
    for i in cand["matched_message_ids"] + cand["additional_message_ids"]:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def merge_candidates(existing: Dict[str, dict], incoming: Dict[str, dict]) -> Dict[str, dict]:
    """Incremental update: union list fields, keep deep-enrichment results, never create a duplicate user."""
    for uid, new in incoming.items():
        old = existing.get(uid)
        if old is None:
            existing[uid] = new
            continue
        for key in ("matched_message_ids", "matched_queries", "matched_keywords"):
            for v in new[key]:
                if v not in old[key]:
                    old[key].append(v)
        old["relevant_channels"].update(new["relevant_channels"])
        for key in ("name", "title", "profile"):
            if new.get(key):
                old[key] = new[key]
        touch(old)
    return existing
