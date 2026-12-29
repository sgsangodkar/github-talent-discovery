"""Rule-based skill extraction from raw messages. No AI involved: only the JD's own terms are looked for."""
import re
from typing import Dict, Iterable, List

from evaluation.scoring import find_terms          # shared whole-word matcher (same one the GitHub tool uses)

_MENTION = re.compile(r"<@[UW][A-Z0-9]+(?:\|[^>]*)?>")
_LINK = re.compile(r"<(https?://[^>|]+)(?:\|([^>]*))?>")
_CHANNEL = re.compile(r"<#[A-Z0-9]+\|([^>]*)>")


def clean_text(text: str) -> str:
    """Strip Slack markup (mentions, link wrappers) but keep code and wording."""
    t = _MENTION.sub("", text or "")
    t = _CHANNEL.sub(r"#\1", t)
    t = _LINK.sub(lambda m: m.group(2) or m.group(1), t)
    return t.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").strip()


def is_substantive(text: str, min_chars: int = 120) -> bool:
    """Long enough to be an explanation, or contains a code block. Reactions/volume are never used."""
    t = clean_text(text)
    return len(t) >= min_chars or "```" in (text or "")


def jd_skill_terms(jd_terms: dict) -> Dict[str, List[str]]:
    """{group: [terms]} for enabled groups."""
    return {g: list(v["terms"]) for g, v in (jd_terms.get("skill_groups") or {}).items()
            if v.get("enabled", True) and v.get("terms")}


def match_message(text: str, groups: Dict[str, List[str]]) -> Dict[str, List[str]]:
    t = clean_text(text)
    out = {}
    for g, terms in groups.items():
        found = find_terms(t, terms)
        if found:
            out[g] = found
    return out


def extract(messages: Iterable[dict], jd_terms: dict, min_chars: int = 120, max_per_skill: int = 5) -> dict:
    """Skills + evidence from a candidate's own messages.

    Returns {"skills": [...], "skill_evidence": {skill: [message_id, ...]}, "topics": [groups],
             "substantive_ids": [ids of substantive messages that match a skill],
             "channels": {channel_id: name}, "keywords": [...]}"""
    groups = jd_skill_terms(jd_terms)
    skills, evidence, topics, substantive, channels, keywords = [], {}, [], [], {}, []
    for m in sorted(messages, key=lambda x: x.get("ts", "")):
        hit = match_message(m.get("text", ""), groups)
        if not hit:
            continue
        for g, terms in hit.items():
            if g not in topics:
                topics.append(g)
            for term in terms:
                if term not in skills:
                    skills.append(term)
                ev = evidence.setdefault(term, [])
                if m["id"] not in ev and len(ev) < max_per_skill:
                    ev.append(m["id"])
                if term not in keywords:
                    keywords.append(term)
        if is_substantive(m.get("text", ""), min_chars) and m["id"] not in substantive:
            substantive.append(m["id"])
        channels[m["channel_id"]] = m.get("channel_name") or m["channel_id"]
    return {"skills": skills, "skill_evidence": evidence, "topics": topics,
            "substantive_ids": substantive, "channels": channels, "keywords": keywords}
