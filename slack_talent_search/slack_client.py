"""Small Slack Web API client: retries, rate limits, pagination, and normalised messages.

Normalised message (everything else in the package uses only this shape):
  {"id": "C123:1700000000.000100", "channel_id", "channel_name", "ts", "user_id", "text",
   "permalink", "thread_ts" (or ""), "is_bot", "source"}
"""
import logging
import time
from typing import Iterator, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import requests

log = logging.getLogger("slack_talent")

BASE = "https://slack.com/api/"
TRANSIENT = {"internal_error", "fatal_error", "service_unavailable", "request_timeout"}


class SlackError(RuntimeError):
    def __init__(self, code: str, method: str = "", detail: str = ""):
        super().__init__(f"{method}: {code}" + (f" ({detail})" if detail else ""))
        self.code, self.method = code, method


def thread_from_permalink(permalink: str) -> str:
    """Slack permalinks to thread replies carry ?thread_ts=...; use it when the API omits thread_ts."""
    try:
        return parse_qs(urlparse(permalink).query).get("thread_ts", [""])[0]
    except ValueError:
        return ""


def msg_id(channel_id: str, ts: str) -> str:
    return f"{channel_id}:{ts}"


def norm_context(m: dict) -> dict:
    """assistant.search.context result -> normalised message."""
    ch, ts = m.get("channel_id") or "", m.get("message_ts") or m.get("ts") or ""
    link = m.get("permalink") or ""
    return {"id": msg_id(ch, ts), "channel_id": ch, "channel_name": m.get("channel_name") or "",
            "ts": ts, "user_id": m.get("author_user_id") or "", "text": m.get("content") or "",
            "permalink": link, "thread_ts": m.get("thread_ts") or thread_from_permalink(link),
            "is_bot": bool(m.get("is_author_bot")), "source": "search"}


def norm_legacy(m: dict) -> dict:
    """search.messages match -> normalised message."""
    chan = m.get("channel") or {}
    ch, ts = chan.get("id") or "", m.get("ts") or ""
    link = m.get("permalink") or ""
    return {"id": msg_id(ch, ts), "channel_id": ch, "channel_name": chan.get("name") or "",
            "ts": ts, "user_id": m.get("user") or "", "text": m.get("text") or "",
            "permalink": link, "thread_ts": m.get("thread_ts") or thread_from_permalink(link),
            "is_bot": bool(m.get("bot_id")), "source": "search"}


def norm_reply(channel_id: str, m: dict) -> dict:
    ts = m.get("ts") or ""
    return {"id": msg_id(channel_id, ts), "channel_id": channel_id, "channel_name": "",
            "ts": ts, "user_id": m.get("user") or "", "text": m.get("text") or "",
            "permalink": "", "thread_ts": m.get("thread_ts") or "",
            "is_bot": bool(m.get("bot_id")), "source": "thread"}


class SlackClient:
    def __init__(self, token: str, timeout: int = 30, min_interval: float = 1.0,
                 max_retries: int = 5, session: Optional[requests.Session] = None):
        if not token:
            raise ValueError("Set SLACK_USER_TOKEN in your .env file.")
        self.session = session or requests.Session()
        self.token, self.timeout = token, timeout
        self.min_interval, self.max_retries = min_interval, max_retries
        self._last = 0.0
        self.api_calls = 0          # real HTTP requests made (for the cache-efficiency report)
        self.scopes: List[str] = []

    # ------------------------------------------------------------ transport
    def call(self, method: str, params: Optional[dict] = None, post: bool = False) -> dict:
        params = {k: v for k, v in (params or {}).items() if v not in (None, "")}
        headers = {"Authorization": f"Bearer {self.token}"}
        for attempt in range(self.max_retries):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                if post:
                    resp = self.session.post(BASE + method, data=params, headers=headers, timeout=self.timeout)
                else:
                    resp = self.session.get(BASE + method, params=params, headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                self._last = time.monotonic()
                if attempt < self.max_retries - 1:
                    time.sleep(min(2 ** attempt, 30))
                    continue
                raise SlackError("network_error", method, str(exc)) from exc
            self._last = time.monotonic()
            self.api_calls += 1
            if resp.headers.get("x-oauth-scopes"):
                self.scopes = [s.strip() for s in resp.headers["x-oauth-scopes"].split(",") if s.strip()]
            if resp.status_code == 429:
                delay = int(resp.headers.get("Retry-After", "30"))
                log.warning("%s rate limited (HTTP 429); waiting %ss", method, delay)
                if attempt < self.max_retries - 1:
                    time.sleep(delay)
                    continue
                raise SlackError("ratelimited", method)
            if resp.status_code >= 500 and attempt < self.max_retries - 1:
                time.sleep(min(2 ** attempt, 30))
                continue
            try:
                data = resp.json()
            except ValueError as exc:
                raise SlackError("bad_response", method, f"HTTP {resp.status_code}") from exc
            if data.get("ok"):
                return data
            code = data.get("error", "unknown_error")
            if code == "ratelimited" and attempt < self.max_retries - 1:
                time.sleep(int(resp.headers.get("Retry-After", "30")))
                continue
            if code in TRANSIENT and attempt < self.max_retries - 1:
                time.sleep(min(2 ** attempt, 30))
                continue
            detail = data.get("needed") or data.get("warning") or ""
            raise SlackError(code, method, detail)
        raise SlackError("retries_exhausted", method)

    # ------------------------------------------------------------ auth / users
    def auth_test(self) -> dict:
        data = self.call("auth.test", post=True)
        data["scopes"] = list(self.scopes)
        return data

    def user_info(self, user_id: str) -> dict:
        """Return a flat profile dict. Falls back to users.profile.get when the title is missing."""
        u = self.call("users.info", {"user": user_id}).get("user", {})
        prof = u.get("profile", {}) or {}
        title = prof.get("title")
        if title is None:
            try:
                title = self.call("users.profile.get", {"user": user_id}).get("profile", {}).get("title", "")
            except SlackError as exc:
                log.info("no title for %s: %s", user_id, exc.code)
                title = ""
        return {"user_id": user_id, "name": prof.get("real_name") or u.get("real_name") or u.get("name") or user_id,
                "display_name": prof.get("display_name") or "", "title": title or "",
                "tz": u.get("tz") or "", "is_bot": bool(u.get("is_bot")), "deleted": bool(u.get("deleted")),
                "is_external": bool(u.get("is_stranger") or u.get("is_restricted")),
                "image": prof.get("image_72") or ""}

    # ------------------------------------------------------------ search
    def search_page(self, backend: str, query: str, cursor: str = "", page: int = 1,
                    channel_types: Optional[list] = None, after_ts: Optional[int] = None,
                    after_date: str = "", modifiers: str = "", include_bots: bool = False
                    ) -> Tuple[List[dict], str]:
        """One page of results. Returns (normalised messages, next_cursor ('' = no more))."""
        if backend == "legacy":
            q = f"{query} after:{after_date}" if after_date else query
            data = self.call("search.messages", {"query": q + (f" {modifiers}" if modifiers else ""),
                                                 "count": 100, "page": page, "sort": "score"})
            block = data.get("messages", {}) or {}
            msgs = [norm_legacy(m) for m in block.get("matches", [])]
            pages = (block.get("paging") or {}).get("pages", page)
            return msgs, (str(page + 1) if page < int(pages or 0) else "")
        data = self.call("assistant.search.context", {
            "query": query, "channel_types": ",".join(channel_types or ["public_channel"]),
            "content_types": "messages", "limit": 20, "sort": "score",
            "include_bots": "true" if include_bots else "false",
            "after": after_ts, "cursor": cursor, "modifiers": modifiers}, post=True)
        res = (data.get("results") or {}).get("messages", [])
        return [norm_context(m) for m in res], (data.get("response_metadata") or {}).get("next_cursor") or ""

    def raw_search(self, backend: str, query: str, channel_types: Optional[list] = None) -> dict:
        """Unparsed first page, for diagnosing zero results. Contains message text: show only to the user."""
        if backend == "legacy":
            return self.call("search.messages", {"query": query, "count": 3})
        return self.call("assistant.search.context", {
            "query": query, "channel_types": ",".join(channel_types or ["public_channel"]),
            "content_types": "messages", "limit": 3}, post=True)

    def iter_search(self, backend: str, query: str, max_pages: int = 3, **kw) -> Iterator[List[dict]]:
        cursor, page = "", 1
        for _ in range(max_pages):
            msgs, nxt = self.search_page(backend, query, cursor=cursor, page=page, **kw)
            yield msgs
            if not nxt:
                return
            cursor, page = nxt, page + 1

    # ------------------------------------------------------------ threads
    def thread_replies(self, channel_id: str, thread_ts: str, page_size: int = 200) -> List[dict]:
        out, cursor = [], ""
        while True:
            data = self.call("conversations.replies", {"channel": channel_id, "ts": thread_ts,
                                                       "limit": page_size, "cursor": cursor})
            out += [norm_reply(channel_id, m) for m in data.get("messages", [])]
            cursor = (data.get("response_metadata") or {}).get("next_cursor") or ""
            if not cursor:
                return out
