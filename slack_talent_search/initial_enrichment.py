"""Initial enrichment: profile lookup + rule-based skill analysis from messages already in the cache."""
import logging
from typing import Optional

from . import skills as skills_mod
from .cache import SlackCache
from .models import all_message_ids, touch
from .scoring import score_candidate
from .slack_client import SlackClient, SlackError

log = logging.getLogger("slack_talent")


def ensure_profile(client: SlackClient, cache: SlackCache, user_id: str) -> Optional[dict]:
    """Cached profile, or fetch it once. Returns None when Slack refuses (missing scope, unknown user)."""
    prof = cache.get_profile(user_id)
    if prof:
        return prof
    try:
        prof = client.user_info(user_id)
    except SlackError as exc:
        if exc.code in ("missing_scope", "invalid_auth", "not_authed", "token_revoked"):
            raise
        log.info("profile unavailable for %s: %s", user_id, exc.code)
        return None
    cache.put_profile(user_id, prof)
    return cache.profiles[user_id]


def apply_profile(cand: dict, prof: Optional[dict]) -> None:
    if prof:
        cand["profile"] = prof
        cand["name"] = prof.get("name") or cand["name"]
        cand["title"] = prof.get("title") or ""


def own_messages(cand: dict, cache: SlackCache) -> list:
    """Messages written by this person (the cache also holds other people's thread messages as context)."""
    return [m for m in cache.get(all_message_ids(cand)) if m["user_id"] == cand["slack_user_id"]]


def apply_analysis(cand: dict, cache: SlackCache, jd_terms: dict, settings: dict, stage: str = "initial") -> dict:
    """(Re)derive skills, evidence, topics and the score from the cached raw messages. Pure rules."""
    ex = skills_mod.extract(own_messages(cand, cache), jd_terms, settings["enrichment"]["substantive_min_chars"])
    cand["extracted_skills"] = ex["skills"]
    cand["skill_evidence"] = ex["skill_evidence"]
    cand["discussion_topics"] = ex["topics"]
    cand["substantive_ids"] = ex["substantive_ids"]
    cand["relevant_channels"] = ex["channels"]
    cand["matched_keywords"] = ex["keywords"]
    res = score_candidate(cand, jd_terms, settings["weights"], stage)
    if stage == "final":
        cand["final_score"], cand["final_breakdown"] = res["total"], res["breakdown"]
    else:
        cand["initial_score"], cand["initial_breakdown"] = res["total"], res["breakdown"]
    touch(cand)
    return res
