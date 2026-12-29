"""A fake Slack workspace so the UI and tests can run the REAL pipeline with no token. Not real people."""
import re
from typing import List

from .slack_client import norm_reply, msg_id, thread_from_permalink

DEMO_JD_TEXT = ("Senior AI Architect. Design multi-agent systems with LangGraph, build RAG pipelines on pgvector, "
                "and evaluate them with Ragas. Healthcare experience preferred.")

DEMO_JD_TERMS = {
    "skill_groups": {
        "agents": {"enabled": True, "terms": ["langgraph", "multi-agent"]},
        "retrieval": {"enabled": True, "terms": ["rag", "pgvector"]},
        "evaluation": {"enabled": True, "terms": ["ragas"]},
    },
    "industry_terms": ["healthcare"], "seniority_terms": ["senior", "principal", "architect"],
    "languages": [], "code_snippets": [], "title": "Senior AI Architect", "source": "demo",
}

USERS = {
    "U001": {"name": "Priya Nair", "title": "Principal AI Architect"},
    "U002": {"name": "Marcus Webb", "title": "Staff ML Engineer"},
    "U003": {"name": "Lena Fischer", "title": "Backend Engineer"},
    "U004": {"name": "Tom Alvarez", "title": ""},
    "U005": {"name": "Sam Okoye", "title": "Data Scientist"},
    "U006": {"name": "BuildBot", "title": "", "is_bot": True},
}
CHANNELS = {"C100": "ml-help", "C200": "ai-platform", "C300": "random"}

LONG_LANGGRAPH = ("We moved our triage workflow to LangGraph: each node owns one tool, state is a typed dict, and the "
                  "supervisor routes on a confidence score. Retries live on the edges, not inside the nodes, which made "
                  "multi-agent debugging far easier.")
LONG_RAG = ("For RAG over clinical notes we chunk by section headers, embed into pgvector with an HNSW index, and rerank "
            "the top 40 with a cross-encoder. Hybrid retrieval beat pure vector search on acronym-heavy queries.")
LONG_RAGAS = ("Ragas faithfulness dropped after we changed the chunk size, so we pinned a golden set of 200 questions "
              "and run Ragas in CI. It caught a regression the manual review missed.")

# (channel, ts, user, text, thread_ts)
MESSAGES = [
    ("C200", "1766000001.000100", "U001", LONG_LANGGRAPH, ""),
    ("C200", "1766000002.000100", "U001", LONG_RAG, ""),
    ("C100", "1766000003.000100", "U001", LONG_RAGAS, ""),
    ("C100", "1766000100.000100", "U005", "Has anyone built a multi-agent flow with LangGraph that survives retries?", ""),
    ("C100", "1766000110.000100", "U001", LONG_LANGGRAPH + " Happy to share the graph definition.", "1766000100.000100"),
    ("C100", "1766000120.000100", "U002", "We use LangGraph too, but with checkpointing in Postgres.", "1766000100.000100"),
    ("C200", "1766000200.000100", "U002", "Quick tip: pgvector needs an index before RAG latency is usable.", ""),
    ("C200", "1766000300.000100", "U003", "Anyone have a good Postgres backup script?", ""),
    ("C300", "1766000400.000100", "U004", "Looking for rag experts, DM me!", ""),
    ("C200", "1766000500.000100", "U006", "Build 4411 finished: ragas job passed", ""),
] + [("C300", f"17660006{i:02d}.000100", "U004", f"rag rag rag {i}", "") for i in range(30)]   # volume, no substance


class FakeSlackClient:
    """Same public methods and return shapes as SlackClient; counts calls so tests can prove reuse."""

    def __init__(self):
        self.api_calls = 0
        self.scopes = ["search:read.public", "users:read", "channels:history"]
        self.search_calls = 0
        self.thread_calls = 0
        self.profile_calls = 0
        self.fail_threads = set()      # (channel, ts) that should raise not_in_channel

    def auth_test(self):
        self.api_calls += 1
        return {"ok": True, "team": "Demo Workspace", "user": "recruiter", "scopes": self.scopes}

    def user_info(self, user_id):
        self.api_calls += 1
        self.profile_calls += 1
        u = USERS.get(user_id, {"name": user_id, "title": ""})
        return {"user_id": user_id, "name": u["name"], "display_name": "", "title": u["title"], "tz": "",
                "is_bot": bool(u.get("is_bot")), "deleted": False, "is_external": False, "image": ""}

    def _norm(self, ch, ts, user, text, thread):
        link = f"https://demo.slack.com/archives/{ch}/p{ts.replace('.', '')}" + (f"?thread_ts={thread}&cid={ch}" if thread else "")
        return {"id": msg_id(ch, ts), "channel_id": ch, "channel_name": CHANNELS[ch], "ts": ts, "user_id": user,
                "text": text, "permalink": link, "thread_ts": thread_from_permalink(link),
                "is_bot": bool(USERS.get(user, {}).get("is_bot")), "source": "search"}

    def search_page(self, backend, query, cursor="", page=1, channel_types=None, after_ts=None, after_date="",
                    modifiers="", include_bots=False):
        self.api_calls += 1
        self.search_calls += 1
        words = [w.strip('"').lower() for w in re.findall(r'"[^"]+"|\S+', query)]
        author = re.search(r"from:<@(\w+)>", modifiers or "")
        hits = [self._norm(*m) for m in MESSAGES
                if all(w in m[3].lower() for w in words) and (not author or m[2] == author.group(1))]
        start = int(cursor or 0)
        chunk = hits[start:start + 20]
        nxt = str(start + 20) if start + 20 < len(hits) else ""
        return chunk, nxt

    def raw_search(self, backend, query, channel_types=None):
        msgs, _ = self.search_page(backend, query)
        return {"ok": True, "results": {"messages": msgs[:3]}}

    def iter_search(self, backend, query, max_pages=3, **kw):
        cursor = ""
        for _ in range(max_pages):
            msgs, nxt = self.search_page(backend, query, cursor=cursor, **kw)
            yield msgs
            if not nxt:
                return
            cursor = nxt

    def thread_replies(self, channel_id, thread_ts, page_size=200):
        self.api_calls += 1
        self.thread_calls += 1
        if (channel_id, thread_ts) in self.fail_threads:
            from .slack_client import SlackError
            raise SlackError("not_in_channel", "conversations.replies")
        return [norm_reply(channel_id, {"user": u, "text": t, "ts": ts, "thread_ts": th or ts})
                for ch, ts, u, t, th in MESSAGES if ch == channel_id and (ts == thread_ts or th == thread_ts)]
