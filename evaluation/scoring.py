from datetime import datetime, timezone
from functools import lru_cache
import re

from criteria import hard


@lru_cache(maxsize=4096)
def _term_regex(term: str):
    """Whole-word, case-insensitive match; spaces/hyphens/underscores are interchangeable."""
    parts = [re.escape(p) for p in re.split(r"[\s\-_]+", term.strip().lower()) if p]
    t = r"[\s\-_]+".join(parts)
    return re.compile(rf"(?<![a-z0-9]){t}(?![a-z0-9])")


def find_terms(text, terms):
    text = (text or "").lower()
    return [t for t in terms if t.strip() and _term_regex(t).search(text)]


def _repo_text(repo):
    return " ".join([
        repo.get("name") or "", repo.get("description") or "",
        " ".join(repo.get("topics") or []),
    ])


def _parse_dt(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def evaluate_candidate(profile, repos, discovery, criteria):
    """Apply the (editable) criteria to one enriched profile. Returns a flat dict."""
    discovery = discovery or {}
    # JD-derived terms; empty when no JD has been processed (those score parts are then skipped).
    groups = {k: v for k, v in (criteria.get("skill_groups") or {}).items() if v.get("enabled", True)}
    industry_terms = criteria.get("industry_terms") or []
    seniority_terms = criteria.get("seniority_terms") or []
    weights = criteria["scoring_weights"]

    fork_en, fork_val = hard(criteria, "exclude_forks_for_evidence")
    ignore_forks = fork_en and bool(fork_val)
    evidence_repos = [r for r in repos
                      if not (ignore_forks and (r.get("fork") or r.get("archived")))]

    bio = profile.get("bio") or ""
    company = profile.get("company") or ""
    profile_text = " ".join([bio, company])
    all_text = " ".join([profile_text] + [_repo_text(r) for r in evidence_repos])

    matched_skills = {}
    for name, g in groups.items():
        found = find_terms(all_text, g.get("terms", []))
        if found:
            matched_skills[name] = found
    industry = find_terms(all_text, industry_terms)
    seniority = find_terms(" ".join([bio, company, profile.get("name") or ""]), seniority_terms)

    all_skill_terms = [t for g in groups.values() for t in g.get("terms", [])]
    now = datetime.now(timezone.utc).timestamp()

    # ---- hard filters (each returns pass/fail + a readable detail) ----
    checks = {}
    en, v = hard(criteria, "min_followers")
    val = profile.get("followers") or 0
    checks["min_followers"] = (en, val >= int(v), f"{val} followers (need {v})")

    en, v = hard(criteria, "min_public_repos")
    val = profile.get("public_repos") or 0
    checks["min_public_repos"] = (en, val >= int(v), f"{val} public repos (need {v})")

    en, v = hard(criteria, "account_created_before")
    created = (profile.get("created_at") or "")[:10]
    checks["account_created_before"] = (en, bool(created) and created < str(v),
                                        f"created {created or '?'} (need before {v})")

    en, v = hard(criteria, "active_within_days")
    cutoff = now - int(v) * 86400
    recent = []
    for r in evidence_repos:
        dt = _parse_dt(r.get("pushed_at"))
        if dt and dt.timestamp() >= cutoff:
            recent.append(r)
    checks["active_within_days"] = (en, bool(recent),
                                    f"{len(recent)} own repos pushed in last {v} days")

    en, v = hard(criteria, "location_terms")
    loc = profile.get("location") or ""
    from .location import match_location          # imported here: location.py itself uses find_terms
    _, expand = hard(criteria, "location_expand_states")
    loc_hit = match_location(loc, v or [], bool(expand))
    checks["location_terms"] = (en, bool(loc_hit),
                                f"location '{loc or 'not set'}'" + (f" (matched {loc_hit})" if loc_hit else ""))

    eligible = all(ok for enabled, ok, _ in checks.values() if enabled)
    failed = [k for k, (enabled, ok, _) in checks.items() if enabled and not ok]
    if profile.get("type") == "Organization":
        eligible = False
        failed.append("is_organization")

    # ---- repo evidence ----
    relevant_recent = []
    for r in recent:
        hit = find_terms(_repo_text(r), all_skill_terms)
        if hit:
            relevant_recent.append((r, hit))
    relevant_recent.sort(key=lambda x: (x[0].get("stargazers_count") or 0), reverse=True)

    # ---- score ----
    n_skill_terms = len(all_skill_terms)
    n_matched = sum(len(v) for v in matched_skills.values())
    parts = {
        "discovery_signals": min(1.0, (discovery.get("source_count") or 0) / 3),
        # full marks at 6 matched JD skills (or all of them, if the JD lists fewer)
        "technical_skill_coverage": min(1.0, n_matched / max(1, min(n_skill_terms, 6))),
        "relevant_repository_evidence": min(1.0, len(relevant_recent) / 5),
        # full marks at 3 matched industry terms (or all of them, if the JD lists fewer)
        "industry_evidence": min(1.0, len(industry) / max(1, min(len(industry_terms), 3))),
        "seniority_evidence": 1.0 if seniority else 0.0,
        "recent_activity": 1.0 if recent else 0.0,
    }
    # A part that the JD gave no terms for cannot score, so drop it and rescale to the full weight
    # total; scores then stay on the same 0-N scale whatever the JD contains.
    applicable = {"discovery_signals", "recent_activity", "relevant_repository_evidence"}
    if n_skill_terms:
        applicable.add("technical_skill_coverage")
    if industry_terms:
        applicable.add("industry_evidence")
    if seniority_terms:
        applicable.add("seniority_evidence")
    if not n_skill_terms:
        applicable.discard("relevant_repository_evidence")
    full = sum(weights.get(k, 0) for k in parts)
    avail = sum(weights.get(k, 0) for k in applicable) or 1
    scale = full / avail
    breakdown = {k: round(parts[k] * weights.get(k, 0) * scale, 1) if k in applicable else 0.0
                 for k in parts}
    total = round(sum(breakdown.values()), 1)

    out = {
        "eligible": eligible,
        "failed_filters": ";".join(failed),
        "filter_details": " | ".join(f"{'PASS' if ok else 'FAIL'} {k}: {d}"
                                     for k, (enabled, ok, d) in checks.items() if enabled),
        "recent_repositories_count": len(recent),
        "matched_skill_groups": ";".join(matched_skills),
        "matched_skill_terms": "; ".join(f"{k}: {', '.join(v)}" for k, v in matched_skills.items()),
        "industry_evidence": ", ".join(industry),
        "seniority_evidence": ", ".join(seniority),
        "top_relevant_repos": " | ".join(
            f"{r.get('full_name')} (★{r.get('stargazers_count') or 0}) [{', '.join(h)}]"
            for r, h in relevant_recent[:5]),
        "score": total,
    }
    out.update({f"score_{k}": v for k, v in breakdown.items()})
    return out
