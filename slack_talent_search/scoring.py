"""Transparent, capped score. Message volume, reactions and posting frequency are never inputs:
every component either counts DISTINCT skills/topics/channels or is capped at a small number of messages."""
from evaluation.scoring import find_terms

COMPONENTS = ["skill_coverage", "evidence_quality", "topic_breadth",
              "profile_match", "channel_relevance", "thread_contribution"]


def score_candidate(cand: dict, jd_terms: dict, weights: dict, stage: str = "initial") -> dict:
    """Returns {"total": 0-100, "breakdown": {component: points}, "applicable": [...]}.

    Components that cannot be judged are dropped and the rest rescaled to 100, so initial and final
    scores are comparable and a missing job title does not count against anyone."""
    groups = {g: v for g, v in (jd_terms.get("skill_groups") or {}).items() if v.get("enabled", True) and v.get("terms")}
    n_terms = sum(len(v["terms"]) for v in groups.values())
    skills = cand.get("extracted_skills") or []
    title = cand.get("title") or ""
    role_words = (jd_terms.get("seniority_terms") or []) + (jd_terms.get("industry_terms") or [])
    all_terms = [t for v in groups.values() for t in v["terms"]]

    parts, applicable = {}, set()
    if n_terms:
        applicable |= {"skill_coverage", "evidence_quality", "topic_breadth", "channel_relevance"}
        parts["skill_coverage"] = min(1.0, len(skills) / max(1, min(n_terms, 6)))
        parts["evidence_quality"] = min(1.0, len(cand.get("substantive_ids") or []) / 3)     # capped: 4th message adds 0
        parts["topic_breadth"] = len(cand.get("discussion_topics") or []) / max(1, len(groups))
        parts["channel_relevance"] = min(1.0, len(cand.get("relevant_channels") or []) / 3)
    if title and (role_words or all_terms):
        applicable.add("profile_match")
        seniority_hit = bool(find_terms(title, jd_terms.get("seniority_terms") or []))
        topic_hit = bool(find_terms(title, (jd_terms.get("industry_terms") or []) + all_terms))
        parts["profile_match"] = 1.0 if seniority_hit and topic_hit else 0.6 if (seniority_hit or topic_hit) else 0.0
    if stage == "final" and n_terms and cand.get("thread_analysis"):     # only when threads were readable
        applicable.add("thread_contribution")
        parts["thread_contribution"] = min(1.0, (cand.get("helpful_threads") or 0) / 2)

    avail = sum(weights.get(k, 0) for k in applicable)
    breakdown = {k: 0.0 for k in COMPONENTS}
    if avail:
        for k in applicable:
            breakdown[k] = round(100 * parts.get(k, 0) * weights.get(k, 0) / avail, 1)
    return {"total": round(sum(breakdown.values()), 1), "breakdown": breakdown, "applicable": sorted(applicable)}
