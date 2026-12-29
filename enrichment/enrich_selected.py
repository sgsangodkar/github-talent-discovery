"""Fetch profile + repos for chosen candidates, and turn raw data into a results table."""
import json
import re
from pathlib import Path
import pandas as pd

from criteria import load_criteria
from evaluation.scoring import evaluate_candidate
from github_api import GitHubClient

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
RAW_PATH = DATA / "enriched_raw.json"

_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def clean_cell(v):
    return _ILLEGAL.sub("", v) if isinstance(v, str) else v


def clean_df(df: pd.DataFrame) -> pd.DataFrame:
    """Strip control characters that make openpyxl raise IllegalCharacterError."""
    return df.map(clean_cell) if hasattr(df, "map") else df.applymap(clean_cell)


def load_raw() -> dict:
    if RAW_PATH.exists():
        return json.loads(RAW_PATH.read_text(encoding="utf-8"))
    return {}


def save_raw(raw: dict) -> None:
    DATA.mkdir(exist_ok=True)
    RAW_PATH.write_text(json.dumps(raw), encoding="utf-8")


def enrich(client: GitHubClient, usernames, raw: dict, progress=None, refetch=False):
    """Fetch profile and repos for each username; results stored in `raw` (and returned).
    Already-fetched users are skipped unless refetch=True. Returns (raw, errors)."""
    errors = []
    todo = [u for u in usernames if refetch or u.lower() not in raw]
    for i, username in enumerate(todo):
        if progress:
            progress(i / max(1, len(todo)), f"Fetching @{username}")
        try:
            profile = client.get_user(username)
            repos = client.get_user_repos(username, max_pages=3)
            raw[username.lower()] = {"profile": profile, "repos": repos}
        except Exception as exc:
            errors.append(f"@{username}: {exc}")
    if progress:
        progress(1.0, "Enrichment finished")
    save_raw(raw)
    return raw, errors


def build_results(raw: dict, discovery_df: pd.DataFrame, criteria: dict):
    """Apply criteria to the raw enriched data. Cheap: no API calls, so criteria edits
    can be re-applied instantly. Returns (results_df, repos_df)."""
    disc = {}
    if discovery_df is not None and not discovery_df.empty:
        disc = {r["username"].lower(): r for r in discovery_df.to_dict("records")}
    rows, repo_rows = [], []
    for key, item in raw.items():
        p, repos = item["profile"], item["repos"]
        d = disc.get(key, {})
        ev = evaluate_candidate(p, repos, d, criteria)
        rows.append({
            "username": p.get("login"), "name": p.get("name"),
            "profile_url": p.get("html_url"), "location": p.get("location"),
            "company": p.get("company"), "bio": p.get("bio"),
            "email_public": p.get("email"), "website": p.get("blog"),
            "twitter": p.get("twitter_username"),
            "followers": p.get("followers"), "public_repos": p.get("public_repos"),
            "created_at": (p.get("created_at") or "")[:10],
            "hireable_self_reported": p.get("hireable"),
            "discovery_sources": d.get("discovery_sources"),
            "matched_queries": d.get("matched_queries"),
            **ev,
        })
        for r in repos:
            repo_rows.append({
                "username": p.get("login"), "repository": r.get("full_name"),
                "description": r.get("description"), "url": r.get("html_url"),
                "language": r.get("language"), "stars": r.get("stargazers_count"),
                "topics": ",".join(r.get("topics") or []),
                "pushed_at": r.get("pushed_at"), "fork": r.get("fork"),
                "archived": r.get("archived")})
    df = pd.DataFrame(rows)
    if not df.empty:
        df = df.sort_values(["eligible", "score"], ascending=[False, False]).reset_index(drop=True)
    return df, pd.DataFrame(repo_rows)


def main():
    """CLI: python main.py enrich  (enriches rows with selected=True in data/candidates.csv)."""
    path = DATA / "candidates.csv"
    if not path.exists():
        raise FileNotFoundError("Run discovery first: python main.py discover")
    cands = pd.read_csv(path)
    if "selected" in cands.columns:
        cands = cands[cands["selected"].astype(str).str.lower().isin(["true", "1", "yes", "y"])]
    criteria = load_criteria()
    s = criteria["search"]
    client = GitHubClient(timeout=s["request_timeout_seconds"],
                          min_interval=s["min_seconds_between_search_requests"],
                          max_retries=s["max_retries"])
    raw, errors = enrich(client, cands["username"].tolist(), load_raw(),
                         lambda f, m: print(f"{f:4.0%} {m}"))
    df, repos = build_results(raw, cands, criteria)
    out = ROOT / "output"
    out.mkdir(exist_ok=True)
    clean_df(df).to_csv(out / "eazyml_github_candidates.csv", index=False)
    print(f"Saved {len(df)} candidates; {len(errors)} errors")
