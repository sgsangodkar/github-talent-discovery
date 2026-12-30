"""Save/load intermediate results so each step survives a refresh or restart.

data/discovery/  candidates_latest.csv, repo_hits_latest.csv, code_hits_latest.csv, queries_latest.json
                 + a timestamped copy of each discovery run
data/results/    results_latest.csv, repos_latest.csv + a timestamped copy of each scoring run
(Enriched raw profiles are saved by enrichment/enrich_selected.py in data/enriched_raw.json.)
"""
import json
from datetime import datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
DISC = ROOT / "data" / "discovery"
RES = ROOT / "data" / "results"


def _read_csv(path) -> pd.DataFrame:
    """A run with no matches saves an empty file; reading it back must give an empty table, not crash."""
    try:
        return pd.read_csv(path)
    except pd.errors.EmptyDataError:
        return pd.DataFrame()


def _stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def save_discovery(cands, repo_hits, code_hits, queries, snapshot=True):
    DISC.mkdir(parents=True, exist_ok=True)
    cands.to_csv(DISC / "candidates_latest.csv", index=False)
    if repo_hits is not None:
        repo_hits.to_csv(DISC / "repo_hits_latest.csv", index=False)
    if code_hits is not None:
        code_hits.to_csv(DISC / "code_hits_latest.csv", index=False)
    (DISC / "queries_latest.json").write_text(json.dumps(queries), encoding="utf-8")
    if snapshot:
        ts = _stamp()
        cands.to_csv(DISC / f"{ts}_candidates.csv", index=False)
        return DISC / f"{ts}_candidates.csv"
    return DISC / "candidates_latest.csv"


def save_selection(cands):
    """Overwrite only the latest candidates file (cheap; used when ticks change)."""
    DISC.mkdir(parents=True, exist_ok=True)
    cands.to_csv(DISC / "candidates_latest.csv", index=False)


def load_candidates() -> pd.DataFrame:
    p = DISC / "candidates_latest.csv"
    if not p.exists():
        return pd.DataFrame()
    df = _read_csv(p).fillna("")
    if df.empty:
        return df
    if "selected" in df.columns:
        df["selected"] = df["selected"].astype(str).str.lower().isin(["true", "1", "yes"])
    else:
        df.insert(0, "selected", False)
    return df


def load_aux(name: str) -> pd.DataFrame:
    p = DISC / f"{name}_latest.csv"
    return _read_csv(p) if p.exists() else pd.DataFrame()


def load_queries():
    p = DISC / "queries_latest.json"
    try:
        q = json.loads(p.read_text(encoding="utf-8"))
        return {k: q.get(k, []) for k in ("user_queries", "repository_queries", "code_queries")}
    except (OSError, ValueError):
        return None


def save_results(results, repos, snapshot=True):
    RES.mkdir(parents=True, exist_ok=True)
    results.to_csv(RES / "results_latest.csv", index=False)
    repos.to_csv(RES / "repos_latest.csv", index=False)
    if snapshot:
        ts = _stamp()
        results.to_csv(RES / f"{ts}_results.csv", index=False)
        return RES / f"{ts}_results.csv"
    return RES / "results_latest.csv"
