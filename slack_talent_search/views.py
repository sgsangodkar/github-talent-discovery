"""Turn candidates + cached raw evidence into tables for display and export."""
from datetime import datetime, timezone
from typing import Dict, List

import pandas as pd

from .skills import clean_text


def fmt_ts(ts: str) -> str:
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return ""


def best_score(c: dict) -> float:
    return c["final_score"] if c.get("final_score") is not None else c["initial_score"]


def candidates_table(cands: Dict[str, dict]) -> pd.DataFrame:
    rows = []
    for c in cands.values():
        fin = c.get("final_score")
        rows.append({
            "slack_user_id": c["slack_user_id"], "name": c["name"], "title": c["title"],
            "status": c["enrichment_status"], "initial_score": c["initial_score"], "final_score": fin,
            "change": round(fin - c["initial_score"], 1) if fin is not None else None,
            "skills": ", ".join(c["extracted_skills"]), "topics": ", ".join(c["discussion_topics"]),
            "channels": ", ".join("#" + n for n in c["relevant_channels"].values()),
            "matched_messages": len(c["matched_message_ids"]),
            "additional_messages": len(c["additional_message_ids"]),
            "substantive_messages": len(c["substantive_ids"]), "helpful_threads": c.get("helpful_threads", 0),
        })
    df = pd.DataFrame(rows)
    if not df.empty:
        df["_s"] = df["final_score"].fillna(df["initial_score"])
        df = df.sort_values("_s", ascending=False).drop(columns="_s").reset_index(drop=True)
    return df


def evidence_rows(cand: dict, cache) -> List[dict]:
    """One row per (skill, message): the supporting raw message for every extracted skill."""
    rows = []
    for skill, ids in cand["skill_evidence"].items():
        for m in cache.get(ids):
            rows.append({"skill": skill, "channel": "#" + (m.get("channel_name") or m["channel_id"]),
                         "date": fmt_ts(m["ts"]), "message": clean_text(m["text"])[:600],
                         "in_thread": bool(m.get("thread_ts")), "permalink": m.get("permalink", "")})
    return rows


def export_frames(cands: Dict[str, dict], cache):
    summary = candidates_table(cands)
    ev = []
    for c in cands.values():
        for r in evidence_rows(c, cache):
            ev.append({"slack_user_id": c["slack_user_id"], "name": c["name"], **r})
    return summary, pd.DataFrame(ev, columns=["slack_user_id", "name", "skill", "channel", "date", "message",
                                              "in_thread", "permalink"])
