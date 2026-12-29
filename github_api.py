import os
import time
import random
from typing import Any, Dict, Iterable, List, Optional
import requests


class GitHubAPIError(RuntimeError):
    pass


class GitHubClient:
    BASE = "https://api.github.com"

    def __init__(self, token: Optional[str] = None, timeout: int = 30,
                 min_interval: float = 2.0, max_retries: int = 5):
        token = token or os.getenv("GITHUB_TOKEN")
        if not token:
            raise ValueError("Set GITHUB_TOKEN in your environment or .env file.")
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "EazyML-GitHub-Talent-Discovery"
        })
        self.timeout = timeout
        self.min_interval = min_interval
        self.max_retries = max_retries
        self._last_request = 0.0

    def request(self, method: str, path: str, params: Optional[dict] = None):
        url = path if path.startswith("http") else self.BASE + path
        for attempt in range(self.max_retries):
            wait = self.min_interval - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            response = self.session.request(
                method, url, params=params, timeout=self.timeout
            )
            self._last_request = time.monotonic()

            body = response.text.lower() if response.status_code == 403 else ""
            is_limited = response.status_code == 429 or (
                response.status_code == 403 and (
                    response.headers.get("X-RateLimit-Remaining") == "0"
                    or response.headers.get("Retry-After")
                    or "rate limit" in body or "abuse" in body))
            if is_limited:
                remaining = response.headers.get("X-RateLimit-Remaining")
                reset = response.headers.get("X-RateLimit-Reset")
                retry_after = response.headers.get("Retry-After")
                if retry_after:
                    delay = int(retry_after)
                elif remaining == "0" and reset:
                    delay = max(1, int(reset) - int(time.time()) + 2)
                else:
                    delay = min(60 * (attempt + 1), 300)
                if attempt < self.max_retries - 1:
                    time.sleep(delay)
                    continue

            if response.status_code >= 500 and attempt < self.max_retries - 1:
                time.sleep(min(2 ** attempt + random.random(), 60))
                continue

            if not response.ok:
                raise GitHubAPIError(
                    f"{response.status_code} for {url}: {response.text[:500]}"
                )
            return response

        raise GitHubAPIError(f"Request failed after retries: {url}")

    def search(self, kind: str, query: str, per_page: int = 100,
               max_pages: int = 10) -> List[dict]:
        endpoint = {
            "users": "/search/users",
            "repositories": "/search/repositories",
            "code": "/search/code"
        }[kind]
        results = []
        for page in range(1, max_pages + 1):
            response = self.request(
                "GET", endpoint,
                params={"q": query, "per_page": min(per_page, 100), "page": page}
            )
            payload = response.json()
            items = payload.get("items", [])
            results.extend(items)
            if len(items) < min(per_page, 100):
                break
            # Search API maximum is 1,000 results per query.
            if page * min(per_page, 100) >= 1000:
                break
        return results

    def get_user(self, username: str) -> dict:
        return self.request("GET", f"/users/{username}").json()

    def get_user_repos(self, username: str, max_pages: int = 3) -> List[dict]:
        repos = []
        for page in range(1, max_pages + 1):
            items = self.request(
                "GET", f"/users/{username}/repos",
                params={"per_page": 100, "page": page, "type": "owner", "sort": "updated"}
            ).json()
            repos.extend(items)
            if len(items) < 100:
                break
        return repos

    def get_contributors(self, owner: str, repo: str, max_pages: int = 2) -> List[dict]:
        result = []
        for page in range(1, max_pages + 1):
            items = self.request(
                "GET", f"/repos/{owner}/{repo}/contributors",
                params={"per_page": 100, "page": page, "anon": "false"}
            ).json()
            if not isinstance(items, list):
                break
            result.extend(items)
            if len(items) < 100:
                break
        return result

    def get_events(self, username: str) -> List[dict]:
        data = self.request(
            "GET", f"/users/{username}/events/public",
            params={"per_page": 100}
        ).json()
        return data if isinstance(data, list) else []
