from pathlib import Path
import pandas as pd

from criteria import load_criteria
from github_api import GitHubClient

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


def _add_signal(store, username, source, query, url=None, detail=None):
    row = store.setdefault(username.lower(), {
        "username": username,
        "profile_url": f"https://github.com/{username}",
        "discovery_sources": set(), "matched_queries": set(),
        "matched_repositories": set(), "matched_code": set(),
    })
    row["discovery_sources"].add(source)
    row["matched_queries"].add(query)
    if source == "repository" and url:
        row["matched_repositories"].add(url)
    if source == "code" and detail:
        row["matched_code"].add(detail)


def discover(client: GitHubClient, queries: dict, search_cfg: dict, progress=None):
    """Run user/repository/code searches.

    queries: {"user_queries": [...], "repository_queries": [...], "code_queries": [...]}
    progress: optional callable(fraction: float, message: str)
    Returns (candidates_df, repo_hits_df, code_hits_df, errors list).
    """
    per_page, max_pages = search_cfg["per_page"], search_cfg["max_pages_per_query"]
    jobs = ([("user", q) for q in queries.get("user_queries", [])]
            + [("repository", q) for q in queries.get("repository_queries", [])]
            + [("code", q) for q in queries.get("code_queries", [])])
    candidates, repo_rows, code_rows, errors = {}, [], [], []

    for i, (kind, query) in enumerate(jobs):
        if progress:
            progress(i / max(1, len(jobs)), f"[{kind}] {query}")
        try:
            if kind == "user":
                for item in client.search("users", query, per_page, max_pages):
                    if item.get("type", "User") == "User":
                        _add_signal(candidates, item["login"], "user", query)
            elif kind == "repository":
                for repo in client.search("repositories", query, per_page, max_pages):
                    owner = repo.get("owner") or {}
                    if not owner.get("login") or owner.get("type") != "User":
                        continue  # skip organizations
                    _add_signal(candidates, owner["login"], "repository", query, repo.get("html_url"))
                    repo_rows.append({
                        "owner": owner["login"], "full_name": repo.get("full_name"),
                        "html_url": repo.get("html_url"), "description": repo.get("description"),
                        "language": repo.get("language"), "stars": repo.get("stargazers_count"),
                        "forks": repo.get("forks_count"), "pushed_at": repo.get("pushed_at"),
                        "query": query})
            else:
                for hit in client.search("code", query, per_page, max_pages):
                    repo = hit.get("repository") or {}
                    owner = repo.get("owner") or {}
                    if not owner.get("login") or owner.get("type") != "User":
                        continue
                    detail = f'{repo.get("full_name", "")}:{hit.get("path", "")}'
                    _add_signal(candidates, owner["login"], "code", query, detail=detail)
                    code_rows.append({
                        "owner": owner["login"], "repository": repo.get("full_name"),
                        "repository_url": repo.get("html_url"), "path": hit.get("path"),
                        "html_url": hit.get("html_url"), "query": query})
        except Exception as exc:  # keep going; report at the end
            errors.append(f"[{kind}] {query}: {exc}")

    rows = [{
        "username": r["username"], "profile_url": r["profile_url"],
        "discovery_sources": ";".join(sorted(r["discovery_sources"])),
        "source_count": len(r["discovery_sources"]),
        "matched_queries": " | ".join(sorted(r["matched_queries"])),
        "matched_repositories": " | ".join(sorted(r["matched_repositories"])),
        "matched_code": " | ".join(sorted(r["matched_code"])),
    } for r in candidates.values()]
    cols = ["username", "profile_url", "discovery_sources", "source_count",
            "matched_queries", "matched_repositories", "matched_code"]
    df = pd.DataFrame(rows, columns=cols)
    if not df.empty:
        df = df.sort_values(["source_count", "username"], ascending=[False, True]).reset_index(drop=True)
    if progress:
        progress(1.0, "Discovery finished")
    return df, pd.DataFrame(repo_rows).drop_duplicates(), pd.DataFrame(code_rows).drop_duplicates(), errors


def main():
    """CLI: python main.py discover  (uses queries from config/search_queries.yaml)."""
    import yaml
    with open(ROOT / "config" / "search_queries.yaml", encoding="utf-8") as f:
        queries = yaml.safe_load(f)
    s = load_criteria()["search"]
    client = GitHubClient(timeout=s["request_timeout_seconds"],
                          min_interval=s["min_seconds_between_search_requests"],
                          max_retries=s["max_retries"])
    df, repos, code, errors = discover(client, queries, s, lambda f, m: print(f"{f:4.0%} {m}"))
    DATA.mkdir(exist_ok=True)
    df.to_csv(DATA / "candidates.csv", index=False)
    repos.to_csv(DATA / "repository_hits.csv", index=False)
    code.to_csv(DATA / "code_hits.csv", index=False)
    print(f"Discovered {len(df)} accounts -> {DATA / 'candidates.csv'}")
    for e in errors:
        print("  warning:", e)
