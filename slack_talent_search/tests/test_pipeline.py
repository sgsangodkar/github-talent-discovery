"""Run from the project root:  python -m unittest discover -s slack_talent_search/tests -t .  -v"""
import copy
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from slack_talent_search import skills
from slack_talent_search.cache import SlackCache
from slack_talent_search.config import load_settings
from slack_talent_search.deep_enrichment import deep_enrich
from slack_talent_search.demo import DEMO_JD_TERMS, FakeSlackClient
from slack_talent_search.discovery import build_queries, run_discovery
from slack_talent_search.scoring import score_candidate
from slack_talent_search.slack_client import SlackClient, SlackError, thread_from_permalink


def settings():
    s = load_settings()
    s["search"]["min_seconds_between_requests"] = 0
    return s


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = settings()
        self.jd = copy.deepcopy(DEMO_JD_TERMS)
        self.cache = SlackCache(Path(self.tmp.name))
        self.client = FakeSlackClient()

    def discover(self, queries, cands=None, cache=None, client=None):
        return run_discovery(client or self.client, cache or self.cache, queries, self.jd, self.settings, cands)


class TestDeduplication(Base):
    def test_one_candidate_per_user_across_queries(self):
        cands, rep = self.discover(["langgraph", "multi-agent", "ragas"])
        self.assertEqual(len([c for c in cands if c == "U001"]), 1)
        u1 = cands["U001"]
        self.assertEqual(len(u1["matched_message_ids"]), len(set(u1["matched_message_ids"])))
        self.assertGreaterEqual(len(u1["matched_queries"]), 2)

    def test_bots_are_excluded(self):
        cands, _ = self.discover(["ragas"])
        self.assertNotIn("U006", cands)

    def test_incremental_merge_keeps_one_record(self):
        cands, _ = self.discover(["langgraph"])
        before = set(cands["U001"]["matched_message_ids"])
        cands, _ = self.discover(["ragas"], cands)
        self.assertEqual(len([u for u in cands if u == "U001"]), 1)
        self.assertTrue(before < set(cands["U001"]["matched_message_ids"]))


class TestCachingAndReuse(Base):
    def test_second_run_makes_no_new_search_or_profile_calls(self):
        cands, _ = self.discover(["langgraph", "rag"])
        searches, profiles = self.client.search_calls, self.client.profile_calls
        self.assertGreater(searches, 0)
        cands, rep = self.discover(["langgraph", "rag"], cands)
        self.assertEqual(self.client.search_calls, searches)
        self.assertEqual(self.client.profile_calls, profiles)
        self.assertEqual(rep["queries_reused"], 2)
        self.assertEqual(rep["profiles_fetched"], 0)

    def test_cache_survives_restart(self):
        self.discover(["langgraph"])
        self.cache.save()
        fresh_cache, fresh_client = SlackCache(Path(self.tmp.name)), FakeSlackClient()
        self.assertEqual(fresh_cache.messages.keys(), self.cache.messages.keys())
        _, rep = self.discover(["langgraph"], cache=fresh_cache, client=fresh_client)
        self.assertEqual(fresh_client.search_calls, 0)
        self.assertEqual(fresh_client.profile_calls, 0)

    def test_messages_are_stored_once(self):
        self.discover(["langgraph"])
        n = len(self.cache.messages)
        self.discover(["langgraph", "multi-agent"])        # overlapping results
        ids = list(self.cache.messages)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), n)

    def test_profile_budget_limits_fetches(self):
        self.settings["enrichment"]["max_users"] = 1
        cands, rep = self.discover(["langgraph", "ragas", "rag"])
        self.assertEqual(rep["profiles_fetched"], 1)
        self.assertGreater(rep["profiles_skipped"], 0)
        self.assertIn("U001", cands)                         # kept, just without a fetched profile


class TestScoringIgnoresVolume(Base):
    def test_thirty_short_messages_do_not_score(self):
        cands, _ = self.discover(["rag", "langgraph", "ragas"])
        spammer, expert = cands["U004"], cands["U001"]
        self.assertGreaterEqual(len(spammer["matched_message_ids"]), 30)
        self.assertEqual(spammer["substantive_ids"], [])
        self.assertEqual(spammer["initial_breakdown"]["evidence_quality"], 0.0)
        self.assertLess(spammer["initial_score"], expert["initial_score"])

    def test_missing_title_is_not_penalised_and_scale_stays_100(self):
        cand = {"extracted_skills": ["langgraph", "multi-agent", "rag", "ragas", "pgvector"], "substantive_ids": ["a", "b", "c"],
                "discussion_topics": ["agents", "retrieval", "evaluation"], "relevant_channels": {"1": "a", "2": "b", "3": "c"},
                "title": "", "helpful_threads": 0}
        res = score_candidate(cand, self.jd, self.settings["weights"], "initial")
        self.assertNotIn("profile_match", res["applicable"])
        self.assertNotIn("thread_contribution", res["applicable"])
        self.assertAlmostEqual(res["total"], 100.0, delta=0.2)

    def test_extra_messages_beyond_three_add_nothing(self):
        base = {"extracted_skills": ["langgraph"], "discussion_topics": ["agents"], "relevant_channels": {"1": "a"},
                "title": "", "substantive_ids": ["1", "2", "3"]}
        more = dict(base, substantive_ids=[str(i) for i in range(50)])
        w = self.settings["weights"]
        self.assertEqual(score_candidate(base, self.jd, w)["total"], score_candidate(more, self.jd, w)["total"])


class TestDeepEnrichment(Base):
    def setUp(self):
        super().setUp()
        self.cands, _ = self.discover(["langgraph"])         # initial pass knows only LangGraph talk

    def deep(self, ids):
        return deep_enrich(self.client, self.cache, self.cands, ids, self.jd, self.settings)

    def test_adds_evidence_and_keeps_initial_score(self):
        c = self.cands["U001"]
        initial_score, initial_skills = c["initial_score"], list(c["extracted_skills"])
        self.assertNotIn("ragas", initial_skills)
        self.deep(["U001"])
        self.assertEqual(c["enrichment_status"], "deep")
        self.assertEqual(c["initial_score"], initial_score)            # kept for comparison
        self.assertIsNotNone(c["final_score"])
        self.assertIn("ragas", c["extracted_skills"])                  # found by the per-author search
        self.assertGreater(len(c["additional_message_ids"]), 0)
        self.assertGreaterEqual(c["helpful_threads"], 1)               # answered a colleague's question in a thread

    def test_threads_fetched_once_and_reused(self):
        self.deep(["U001"])
        self.assertEqual(self.client.thread_calls, 1)
        rep = self.deep(["U001"])                                      # repeat: nothing new to fetch
        self.assertEqual(self.client.thread_calls, 1)
        self.assertEqual(rep["searches_run"], 0)
        self.assertEqual(rep["threads_fetched"], 0)
        self.assertEqual(rep["new_messages"], 0)

    def test_second_candidate_reuses_shared_thread(self):
        self.deep(["U001"])
        self.discover(["langgraph"], self.cands)                        # U002 is in the same thread
        rep = self.deep(["U002"])
        self.assertEqual(self.client.thread_calls, 1)                  # still one call in total
        self.assertEqual(rep["threads_reused"], 1)

    def test_only_missing_terms_are_searched_later(self):
        self.deep(["U001"])
        done = set(self.cands["U001"]["searched_terms"])
        self.settings["enrichment"]["max_search_terms_per_candidate"] = 10
        calls = self.client.search_calls
        self.deep(["U001"])
        self.assertTrue(done.issubset(self.cands["U001"]["searched_terms"]))
        self.assertEqual(len(self.cands["U001"]["searched_terms"]), len(set(self.cands["U001"]["searched_terms"])))
        self.assertLessEqual(self.client.search_calls - calls, 5)

    def test_unreadable_thread_is_recorded_not_fatal(self):
        self.client.fail_threads.add(("C100", "1766000100.000100"))
        rep = self.deep(["U001"])
        self.assertEqual(rep["threads_failed"], 1)
        self.assertEqual(list(self.cands["U001"]["thread_errors"].values()), ["not_in_channel"])
        self.assertEqual(self.cands["U001"]["enrichment_status"], "deep")

    def test_summarizer_output_is_kept_separate(self):
        self.deep(["U001"])
        before = list(self.cands["U001"]["extracted_skills"])
        deep_enrich(self.client, self.cache, self.cands, ["U001"], self.jd, self.settings,
                    summarizer=lambda c, msgs: {"summary": "ok", "model": "m"})
        self.assertEqual(self.cands["U001"]["ai_analysis"]["summary"], "ok")
        self.assertEqual(self.cands["U001"]["extracted_skills"], before)


class TestQueriesAndSkills(unittest.TestCase):
    def test_queries_come_only_from_jd_terms(self):
        qs = build_queries(DEMO_JD_TERMS)
        self.assertIn("langgraph", qs)
        self.assertIn('"multi-agent"'.replace('"', ''), [q.strip('"') for q in qs])
        self.assertTrue(all(isinstance(q, str) and q for q in qs))
        self.assertEqual(len(qs), len({q.lower() for q in qs}))

    def test_clean_text_and_substantive(self):
        raw = "<@U123> see <https://x.io/a|the docs> in <#C1|ml-help> &amp; run ```code```"
        self.assertEqual(skills.clean_text(raw), "see the docs in #ml-help & run ```code```")
        self.assertTrue(skills.is_substantive("```x```"))
        self.assertFalse(skills.is_substantive("rag?"))

    def test_whole_word_matching(self):
        hit = skills.match_message("Our storage average is fine, RAG works", skills.jd_skill_terms(DEMO_JD_TERMS))
        self.assertEqual(hit, {"retrieval": ["rag"]})


class FakeResp:
    def __init__(self, data, status=200, headers=None):
        self._d, self.status_code, self.headers = data, status, headers or {}

    def json(self):
        return self._d


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def _next(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self.responses.pop(0)

    def get(self, url, **kw):
        return self._next("GET", url, **kw)

    def post(self, url, **kw):
        return self._next("POST", url, **kw)


class TestClient(unittest.TestCase):
    def client(self, responses, **kw):
        sess = FakeSession(responses)
        return SlackClient("xoxp-test", min_interval=0, session=sess, **kw), sess

    def test_retries_after_ratelimited_and_honours_retry_after(self):
        c, sess = self.client([FakeResp({"ok": False, "error": "ratelimited"}, 429, {"Retry-After": "7"}),
                               FakeResp({"ok": True, "user": {"id": "U1", "profile": {"title": "Eng", "real_name": "A"}}})])
        with mock.patch.object(time, "sleep") as sleep:
            prof = c.user_info("U1")
        sleep.assert_any_call(7)
        self.assertEqual(prof["title"], "Eng")
        self.assertEqual(len(sess.calls), 2)

    def test_error_codes_raise(self):
        c, _ = self.client([FakeResp({"ok": False, "error": "missing_scope", "needed": "users:read"})])
        with self.assertRaises(SlackError) as cm:
            c.call("users.info", {"user": "U1"})
        self.assertEqual(cm.exception.code, "missing_scope")

    def test_context_search_paginates_with_cursor(self):
        page = lambda n, cur: FakeResp({"ok": True, "results": {"messages": [
            {"channel_id": "C1", "message_ts": f"1.{n}", "author_user_id": "U1", "content": "x",
             "permalink": "https://a.slack.com/archives/C1/p1?thread_ts=9.1&cid=C1"}]},
            "response_metadata": {"next_cursor": cur}})
        c, sess = self.client([page(1, "abc"), page(2, "")])
        pages = list(c.iter_search("context", "rag", max_pages=5))
        self.assertEqual(len(pages), 2)
        self.assertEqual(sess.calls[1][2]["data"]["cursor"], "abc")
        self.assertEqual(pages[0][0]["thread_ts"], "9.1")              # parsed from the permalink

    def test_user_info_falls_back_to_profile_get_for_title(self):
        c, sess = self.client([FakeResp({"ok": True, "user": {"id": "U1", "profile": {"real_name": "A"}}}),
                               FakeResp({"ok": True, "profile": {"title": "Architect"}})])
        self.assertEqual(c.user_info("U1")["title"], "Architect")

    def test_thread_replies_follow_cursor(self):
        mk = lambda ts, cur: FakeResp({"ok": True, "messages": [{"user": "U1", "text": "t", "ts": ts, "thread_ts": "1.0"}],
                                       "response_metadata": {"next_cursor": cur}})
        c, _ = self.client([mk("1.0", "n"), mk("1.1", "")])
        self.assertEqual([m["ts"] for m in c.thread_replies("C1", "1.0")], ["1.0", "1.1"])

    def test_permalink_thread_parse(self):
        self.assertEqual(thread_from_permalink("https://x/archives/C1/p2?thread_ts=5.5&cid=C1"), "5.5")
        self.assertEqual(thread_from_permalink("https://x/archives/C1/p2"), "")


if __name__ == "__main__":
    unittest.main()
