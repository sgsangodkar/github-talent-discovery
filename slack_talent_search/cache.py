"""Persistent raw-evidence store. Raw Slack data lives here and nowhere else; candidates only hold IDs.

Files in data/slack/:  messages.json  threads.json  profiles.json  queries.json
Everything is keyed so the same message / thread / profile / search is never fetched or stored twice.
"""
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .config import DATA_DIR


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_atomic(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


class SlackCache:
    def __init__(self, directory: Path = DATA_DIR, persist: bool = True):
        self.dir, self.persist = Path(directory), persist
        self.messages: Dict[str, dict] = _read(self.dir / "messages.json") if persist else {}
        self.threads: Dict[str, dict] = _read(self.dir / "threads.json") if persist else {}
        self.profiles: Dict[str, dict] = _read(self.dir / "profiles.json") if persist else {}
        self.queries: Dict[str, dict] = _read(self.dir / "queries.json") if persist else {}
        self.hits = {"query": 0, "thread": 0, "profile": 0}      # reuse counters for the efficiency report

    # ---- messages -------------------------------------------------------
    def add_messages(self, msgs: Iterable[dict]) -> List[str]:
        """Store messages (deduplicated by id). Returns the ids, new or not."""
        ids = []
        for m in msgs:
            if not m.get("id") or not m.get("user_id"):
                continue
            old = self.messages.get(m["id"])
            if old is None:
                self.messages[m["id"]] = m
            else:                                    # fill gaps only; never overwrite what we have
                for k, v in m.items():
                    if v and not old.get(k):
                        old[k] = v
            ids.append(m["id"])
        return ids

    def get(self, ids: Iterable[str]) -> List[dict]:
        return [self.messages[i] for i in ids if i in self.messages]

    # ---- searches -------------------------------------------------------
    def fresh_query(self, key: str, ttl_hours: float) -> Optional[List[str]]:
        rec = self.queries.get(key)
        if not rec:
            return None
        age = datetime.now(timezone.utc) - datetime.fromisoformat(rec["fetched_at"])
        if age > timedelta(hours=ttl_hours):
            return None
        self.hits["query"] += 1
        return rec["message_ids"]

    def put_query(self, key: str, ids: List[str]) -> None:
        self.queries[key] = {"fetched_at": _now(), "message_ids": ids}

    # ---- threads --------------------------------------------------------
    @staticmethod
    def thread_key(channel_id: str, thread_ts: str) -> str:
        return f"{channel_id}:{thread_ts}"

    def get_thread(self, channel_id: str, thread_ts: str) -> Optional[dict]:
        t = self.threads.get(self.thread_key(channel_id, thread_ts))
        if t and not t.get("error"):
            self.hits["thread"] += 1
            return t
        return None

    def put_thread(self, channel_id: str, thread_ts: str, ids: List[str], error: str = "") -> None:
        self.threads[self.thread_key(channel_id, thread_ts)] = {
            "fetched_at": _now(), "message_ids": ids, "error": error}

    # ---- profiles -------------------------------------------------------
    def get_profile(self, user_id: str) -> Optional[dict]:
        p = self.profiles.get(user_id)
        if p:
            self.hits["profile"] += 1
        return p

    def put_profile(self, user_id: str, profile: dict) -> None:
        self.profiles[user_id] = {**profile, "fetched_at": _now()}

    # ---- persistence ----------------------------------------------------
    def save(self) -> None:
        if not self.persist:
            return
        for name, obj in (("messages", self.messages), ("threads", self.threads),
                          ("profiles", self.profiles), ("queries", self.queries)):
            _write_atomic(self.dir / f"{name}.json", obj)

    def stats(self) -> dict:
        return {"messages": len(self.messages), "threads": len(self.threads),
                "profiles": len(self.profiles), "searches": len(self.queries), **{f"reused_{k}": v for k, v in self.hits.items()}}


def save_json(name: str, obj, directory: Path = DATA_DIR) -> None:
    _write_atomic(Path(directory) / name, obj)


def load_json(name: str, default=None, directory: Path = DATA_DIR):
    data = _read(Path(directory) / name)
    return data if data else default
