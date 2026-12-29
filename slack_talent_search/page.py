"""Streamlit UI for Slack Talent Search. Call render() from a page script.

All session-state keys start with `sl_` so this page can never collide with the GitHub page."""
import io
import json
import logging
import os

import pandas as pd
import streamlit as st

from enrichment.enrich_selected import clean_df          # shared helper: strips characters Excel rejects
from jd.query_builder import extract_signals, fetch_jd, llm_signals

from . import ai, demo, views
from .cache import SlackCache, load_json, save_json
from .config import SCOPES, TOKEN_ENV, get_token, load_settings, save_settings
from .deep_enrichment import deep_enrich
from .discovery import FATAL, build_queries, run_discovery
from .slack_client import SlackClient, SlackError

log = logging.getLogger("slack_talent")
if not log.handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

COMPONENT_LABELS = {
    "skill_coverage": "Skill coverage", "evidence_quality": "Evidence quality", "topic_breadth": "Topic breadth",
    "profile_match": "Profile match", "channel_relevance": "Channel relevance", "thread_contribution": "Thread contribution"}


def render():
    ss = st.session_state
    ss.setdefault("sl_settings", load_settings())
    ss.setdefault("sl_jd_terms", load_json("jd_terms.json", {}))
    ss.setdefault("sl_queries", load_json("queries.json", {}).get("queries", []))
    ss.setdefault("sl_cands", load_json("candidates.json", {}))
    ss.setdefault("sl_cache", SlackCache())
    ss.setdefault("sl_ver", 0)
    ss.setdefault("sl_selected", [])
    ss.setdefault("sl_jd_text", "")
    ss.setdefault("sl_demo", False)
    S = ss.sl_settings

    # ------------------------------------------------------------------ helpers
    def persist():
        if ss.sl_demo:
            return                                     # demo data never touches the saved files
        save_json("jd_terms.json", ss.sl_jd_terms)
        save_json("queries.json", {"queries": ss.sl_queries})
        save_json("candidates.json", ss.sl_cands)
        ss.sl_cache.save()

    def make_client():
        if ss.sl_demo:
            return demo.FakeSlackClient()
        token = get_token()
        if not token:
            st.error(f"{TOKEN_ENV} is not set. Add it to the .env file next to app.py (see Slack connection below), "
                     "then restart the app.")
            st.stop()
        s = S["search"]
        return SlackClient(token, timeout=s["timeout_seconds"], min_interval=s["min_seconds_between_requests"],
                           max_retries=s["max_retries"])

    def set_queries(queries):
        ss.sl_queries = queries
        ss["sl_q_text"] = "\n".join(queries)

    def rebuild_queries():                              # button callback
        set_queries(build_queries(ss.sl_jd_terms))

    def load_demo():                                    # button callback: runs the REAL pipeline on fake data
        ss.sl_demo = True
        ss.sl_cache = SlackCache(persist=False)
        ss.sl_jd_text = demo.DEMO_JD_TEXT
        ss.sl_jd_terms = json.loads(json.dumps(demo.DEMO_JD_TERMS))
        ss.sl_ver += 1
        set_queries(build_queries(ss.sl_jd_terms))
        client = demo.FakeSlackClient()
        ss.sl_cands, ss.sl_report = run_discovery(client, ss.sl_cache, ss.sl_queries, ss.sl_jd_terms, S)
        ss.sl_selected = ["U001", "U002"]
        ss.sl_deep_report = deep_enrich(client, ss.sl_cache, ss.sl_cands, ss.sl_selected, ss.sl_jd_terms, S)

    # ------------------------------------------------------------------ header
    st.title("Slack talent search")
    st.caption("Finds people through what they discuss in Slack. Separate from the GitHub tool: its own state, "
               "data folder (data/slack/) and settings.")
    if ss.sl_demo:
        st.warning("Demo mode: a fake workspace is used and nothing is saved. Refresh the page to leave it.")
    else:
        st.button("Try a demo workspace (fake people, no Slack token needed)", on_click=load_demo, key="sl_demo_btn")

    tab_jd, tab_crit, tab_disc, tab_sel, tab_res = st.tabs(
        ["1 · Job & queries", "2 · Criteria", "3 · Discovery", "4 · Candidates & deep enrichment", "5 · Final results"])

    # ------------------------------------------------------------------ 1. JD
    with tab_jd:
        with st.expander("Slack connection and required permissions", expanded=not get_token() and not ss.sl_demo):
            st.markdown(
                f"Create a Slack app in your workspace, add these **user token** scopes, install it, and put the token "
                f"(`xoxp-…`) in `.env` as `{TOKEN_ENV}`. Bot tokens cannot be used for search.\n\n"
                + "\n".join(f"- **{k}**: `{'`, `'.join(v)}`" for k, v in SCOPES.items())
                + "\n\nOnly channels the token's owner can already see are searchable. Direct messages are never read. "
                  "Private channels are searched only if you enable them on the Criteria tab. A workspace admin may "
                  "need to approve the app, and Slack's retention settings limit how far back messages exist.")
            st.write(f"Token: {'✅ found' if get_token() else '❌ not set'}")
            if st.button("Check connection", disabled=not get_token()):
                try:
                    info = make_client().auth_test()
                    st.success(f"Connected to **{info.get('team')}** as **{info.get('user')}**.")
                    need = ["search:read" if S["search"]["backend"] == "legacy" else "search:read.public", "users:read"]
                    missing = [n for n in need if n not in info["scopes"]]
                    st.write("Scopes granted:", ", ".join(info["scopes"]) or "(Slack did not report any)")
                    if missing and info["scopes"]:
                        st.warning("Missing: " + ", ".join(missing))
                except SlackError as exc:
                    st.error(f"Slack said: {exc.code}")

        st.subheader("Job description")
        url = st.text_input("Job posting link (optional)", key="sl_url")
        c1, c2, c3 = st.columns([1, 2, 1], vertical_alignment="center")
        if c1.button("Fetch from link", disabled=not url, key="sl_fetch"):
            try:
                ss.sl_jd_fetched = fetch_jd(url)
            except Exception as exc:
                ss.sl_jd_fetched = ""
                st.error(f"Could not read that page: {exc}")
        if ss.get("sl_jd_fetched"):
            c2.markdown(f":green[✅ JD fetched ({len(ss.sl_jd_fetched):,} characters)]")
        if ss.get("jd_text") and c3.button("Copy JD from GitHub tab", key="sl_copy"):
            ss.sl_jd_text = ss.jd_text
            st.rerun()
        ss.sl_jd_text = st.text_area("…or paste the job description", ss.sl_jd_text, height=220, key="sl_jd_box")
        jd_all = (ss.get("sl_jd_fetched", "") + "\n" + ss.sl_jd_text).strip()
        use_llm = st.checkbox("Use OpenAI to extract skills", value=bool(os.getenv("OPENAI_API_KEY")), key="sl_llm",
                              help="Needs OPENAI_API_KEY in .env. Sends the JD text to OpenAI.")
        if st.button("Generate Slack queries", type="primary", disabled=not jd_all, key="sl_gen"):
            try:
                with st.spinner("Reading the job description…"):
                    sig = llm_signals(jd_all) if use_llm else extract_signals(jd_all)
                ss.sl_jd_terms = sig
                ss.sl_ver += 1
                set_queries(build_queries(sig))
                persist()
                if not sig["skill_groups"]:
                    st.warning("No skills found in this JD. Check the pasted text, or use OpenAI extraction.")
            except Exception as exc:
                st.error(f"Extraction failed: {exc}")
        if ss.sl_jd_terms:
            ss.setdefault("sl_q_text", "\n".join(ss.sl_queries))
            st.subheader("Slack search queries (editable, one per line)")
            st.caption("Slack ANDs the words in a query. Quote phrases. Skills come from the JD only; edit them on the Criteria tab.")
            text = st.text_area("Queries", height=200, key="sl_q_text", label_visibility="collapsed")
            ss.sl_queries = [q.strip() for q in text.splitlines() if q.strip()]

    # ------------------------------------------------------------------ 2. Criteria
    with tab_crit:
        st.header("A · From the job description")
        jt = ss.sl_jd_terms
        if not jt:
            st.info("Nothing yet. Add a job description on the first tab and click **Generate Slack queries**.")
        else:
            ver = ss.sl_ver
            st.caption(f"Read from the JD ({jt.get('source', '')}). Untick or edit anything wrong; candidates are scored against these.")
            grows = [{"Include": g.get("enabled", True), "Group": n, "Skills (comma-separated)": ", ".join(g["terms"])}
                     for n, g in jt["skill_groups"].items()]
            ged = st.data_editor(pd.DataFrame(grows, columns=["Include", "Group", "Skills (comma-separated)"]),
                                 hide_index=True, width="stretch", num_rows="dynamic", key=f"sl_ed_sk_{ver}")
            groups = {}
            for _, r in ged.iterrows():
                name = str(r["Group"]).strip()
                if name and name != "nan":
                    terms = [t.strip() for t in str(r["Skills (comma-separated)"]).split(",") if t.strip() and t.strip() != "nan"]
                    groups[name] = {"enabled": bool(r["Include"]), "terms": terms}
            jt["skill_groups"] = groups
            c1, c2 = st.columns(2)
            for col, key, title, hint in [(c1, "industry_terms", "Industry / domain", "Words describing the field."),
                                          (c2, "seniority_terms", "Seniority / role words", "Matched against the Slack job title.")]:
                with col:
                    st.subheader(title)
                    st.caption(hint)
                    ed = st.data_editor(pd.DataFrame({"term": jt.get(key, [])}, columns=["term"]), hide_index=True,
                                        num_rows="dynamic", width="stretch", key=f"sl_ed_{key}_{ver}")
                    jt[key] = [t.strip() for t in ed["term"].dropna().astype(str) if t.strip()]
            st.button("Rebuild queries from these terms", on_click=rebuild_queries, key="sl_rebuild")
            persist()

        st.divider()
        st.header("B · Slack search settings and score weights")
        s = S["search"]
        c1, c2 = st.columns(2)
        s["backend"] = c1.selectbox("Search method", ["context", "legacy"], index=["context", "legacy"].index(s["backend"]),
                                    format_func=lambda b: {"context": "assistant.search.context (current, recommended)",
                                                           "legacy": "search.messages (legacy)"}[b])
        s["channel_types"] = c2.multiselect("Where to search", ["public_channel", "private_channel", "mpim"],
                                            default=s["channel_types"] or ["public_channel"],
                                            help="Direct messages are never searched.") or ["public_channel"]
        if set(s["channel_types"]) != {"public_channel"}:
            st.warning("Private channels and group DMs hold people's non-public conversations. Only enable them if "
                       "your workspace policy allows this use, and keep candidate data restricted.")
        c1, c2, c3, c4 = st.columns(4)
        s["days_back"] = int(c1.number_input("Days back", 7, 3650, int(s["days_back"])))
        s["max_pages_per_query"] = int(c2.number_input("Pages per query", 1, 10, int(s["max_pages_per_query"])))
        S["enrichment"]["max_users"] = int(c3.number_input("Profiles to fetch", 5, 1000, int(S["enrichment"]["max_users"])))
        s["query_cache_hours"] = int(c4.number_input("Reuse saved searches (hours)", 0, 720, int(s["query_cache_hours"])))
        c1, c2, c3 = st.columns(3)
        S["enrichment"]["max_threads_per_candidate"] = int(c1.number_input("Threads per candidate (deep)", 0, 50, int(S["enrichment"]["max_threads_per_candidate"])))
        S["enrichment"]["replies_page_size"] = int(c2.number_input("Thread page size", 15, 1000, int(S["enrichment"]["replies_page_size"]),
                                                                   help="Use 15 if Slack limits your app (see settings.yaml)."))
        S["enrichment"]["substantive_min_chars"] = int(c3.number_input("Substantive message length", 20, 1000, int(S["enrichment"]["substantive_min_chars"])))
        wdesc = {"skill_coverage": "Distinct JD skills found in their messages",
                 "evidence_quality": "Substantive messages about those skills (capped at 3)",
                 "topic_breadth": "Skill groups covered", "profile_match": "Slack job title matches JD role words (skipped if no title)",
                 "channel_relevance": "Distinct relevant channels (capped at 3)",
                 "thread_contribution": "Substantive replies helping others (deep enrichment only)"}
        wed = st.data_editor(pd.DataFrame([{"Component": k, "Points": v, "What it measures": wdesc.get(k, "")}
                                           for k, v in S["weights"].items()]),
                             hide_index=True, width="stretch", disabled=["Component", "What it measures"], key="sl_ed_w")
        S["weights"] = {r["Component"]: float(r["Points"]) for _, r in wed.iterrows()}
        st.caption("Scores run 0-100. Message counts, reactions and posting frequency are never scored.")
        if st.button("Save settings to slack_talent_search/settings.yaml", key="sl_save_settings"):
            save_settings(S)
            st.success("Saved.")

    # ------------------------------------------------------------------ 3. Discovery + initial enrichment
    with tab_disc:
        st.subheader("Discovery + initial enrichment (one step)")
        st.write("Searches Slack, groups the matches by author, fetches each author's profile, extracts skills with "
                 "supporting messages, and gives an initial score. Everything fetched is cached, so deep enrichment "
                 "and repeat runs reuse it.")
        n = len(ss.sl_queries)
        st.write(f"{n} queries · {S['search']['backend']} search · {', '.join(S['search']['channel_types'])} · "
                 f"last {S['search']['days_back']} days")
        refresh = st.checkbox("Ignore saved searches and ask Slack again", key="sl_refresh")
        if st.button("Search Slack and build profiles", type="primary", disabled=n == 0 or not ss.sl_jd_terms, key="sl_run"):
            client = make_client()
            bar, label = st.progress(0.0), st.empty()

            def cb(frac, msg):
                bar.progress(min(1.0, max(0.0, frac)), text=msg)
                label.caption(msg)
            try:
                ss.sl_cands, ss.sl_report = run_discovery(client, ss.sl_cache, ss.sl_queries, ss.sl_jd_terms, S,
                                                          ss.sl_cands, cb, refresh)
                persist()
            except SlackError as exc:
                persist()
                st.error(f"Slack stopped the search: {exc.code}"
                         + (" — check the token's scopes (Slack connection, tab 1)." if exc.code == "missing_scope" else ""))
        rep = ss.get("sl_report")
        if rep:
            m = st.columns(5)
            m[0].metric("Messages found", rep["messages"])
            m[1].metric("Authors", rep["authors"])
            m[2].metric("Profiles fetched", rep["profiles_fetched"], f"{rep['profiles_reused']} reused")
            m[3].metric("Searches reused", f"{rep['queries_reused']}/{rep['queries']}")
            m[4].metric("Slack API calls", rep["api_calls"])
            if rep["profiles_skipped"]:
                st.info(f"{rep['profiles_skipped']} lower-ranked authors have no profile yet (raise 'Profiles to fetch').")
            if rep["bots_or_deleted"]:
                st.caption(f"{rep['bots_or_deleted']} bot or deactivated accounts were left out.")
            for e in rep["errors"]:
                st.warning(e)
            if rep["messages"] == 0:
                st.error("Slack returned no messages for any query. Common causes: queries too narrow (Slack needs "
                         "every word to match, so try single words); the 'days back' window is short; a zero-result "
                         "search was saved (tick 'Ignore saved searches' and rerun); the token's owner is not in the "
                         "channels; or a missing search scope. Use 'Test one search' below to see Slack's raw reply.")
            with st.expander("Messages found per query", expanded=rep["messages"] == 0):
                st.dataframe(pd.DataFrame(rep.get("per_query", [])), hide_index=True, width="stretch")

        with st.expander("Test one search (shows Slack's raw reply)"):
            tq = st.text_input("Query", value=(ss.sl_queries[0] if ss.sl_queries else ""), key="sl_test_q")
            tb = st.radio("Method to test", ["context", "legacy"], horizontal=True, key="sl_test_backend",
                          index=["context", "legacy"].index(S["search"]["backend"]),
                          help="legacy = search.messages, needs the search:read user scope.")
            if st.button("Run test search", key="sl_test_btn", disabled=not tq):
                try:
                    raw = make_client().raw_search(tb, tq, S["search"]["channel_types"])
                    block = raw.get("results", raw.get("messages", {})) or {}
                    n = len(block.get("messages", block.get("matches", [])))
                    st.write(f"HTTP ok · **{n}** messages on the first page · top-level keys: `{', '.join(raw)}`")
                    shape = {k: (f"list of {len(v)}" if isinstance(v, list) else type(v).__name__)
                             for k, v in block.items()} if isinstance(block, dict) else str(type(block).__name__)
                    st.write(f"Inside `results`: `{shape}`")
                    st.write(f"response_metadata: `{raw.get('response_metadata')}`")
                    if n == 0:
                        st.info("Slack accepted the request but found nothing. Try one common word you know appears "
                                "in a public channel; if that is also empty, the token cannot see those channels or lacks the scope.")
                    st.json(raw, expanded=False)
                except SlackError as exc:
                    st.error(f"Slack said: {exc}")
        if ss.sl_cands:
            st.write(f"**{len(ss.sl_cands)} candidates.** Review and choose people on the next tab.")
            tbl = views.candidates_table(ss.sl_cands)
            st.dataframe(tbl[["name", "title", "initial_score", "skills", "channels", "matched_messages"]],
                         hide_index=True, width="stretch")

    # ------------------------------------------------------------------ 4. Select + deep enrichment
    with tab_sel:
        if not ss.sl_cands:
            st.info("Run discovery first.")
        else:
            tbl = views.candidates_table(ss.sl_cands)
            q = st.text_input("Filter by name, title, skill or channel", key="sl_filter")
            if q:
                blob = tbl[["name", "title", "skills", "topics", "channels"]].fillna("").agg(" ".join, axis=1)
                tbl = tbl[blob.str.contains(q, case=False, regex=False)]
            tbl = tbl.copy()
            tbl.insert(0, "select", tbl["slack_user_id"].isin(ss.sl_selected))
            b1, b2, b3 = st.columns([1, 1, 3])
            top_n = b3.number_input("Select top N by score", 1, max(1, len(ss.sl_cands)), min(10, max(1, len(ss.sl_cands))), key="sl_topn")
            if b1.button("Select all shown", key="sl_all"):
                ss.sl_selected = sorted(set(ss.sl_selected) | set(tbl["slack_user_id"]))
                st.rerun()
            if b2.button("Clear", key="sl_clear"):
                ss.sl_selected = []
                st.rerun()
            if b3.button(f"Select top {int(top_n)}", key="sl_topbtn"):
                ss.sl_selected = list(views.candidates_table(ss.sl_cands)["slack_user_id"].head(int(top_n)))
                st.rerun()
            edited = st.data_editor(
                tbl[["select", "name", "title", "initial_score", "skills", "topics", "channels", "status", "slack_user_id"]],
                hide_index=True, width="stretch", height=380, key="sl_ed_cands",
                disabled=[c for c in ["name", "title", "initial_score", "skills", "topics", "channels", "status", "slack_user_id"]])
            shown = set(edited["slack_user_id"])
            chosen = set(edited.loc[edited["select"], "slack_user_id"])
            ss.sl_selected = sorted((set(ss.sl_selected) - shown) | chosen)

            st.subheader("Candidate evidence")
            pick = st.selectbox("Candidate", list(tbl["slack_user_id"]), key="sl_pick",
                                format_func=lambda u: f"{ss.sl_cands[u]['name']} — {ss.sl_cands[u]['title'] or 'no title'}") if len(tbl) else None
            if pick:
                c = ss.sl_cands[pick]
                st.write(f"**Skills:** {', '.join(c['extracted_skills']) or '—'}  \n"
                         f"**Topics:** {', '.join(c['discussion_topics']) or '—'}  \n"
                         f"**Channels:** {', '.join('#' + n for n in c['relevant_channels'].values()) or '—'}  \n"
                         f"**Initial score:** {c['initial_score']}")
                ev = pd.DataFrame(views.evidence_rows(c, ss.sl_cache))
                if ev.empty:
                    st.caption("No supporting messages.")
                else:
                    st.dataframe(ev, hide_index=True, width="stretch",
                                 column_config={"permalink": st.column_config.LinkColumn("open in Slack")})

            st.subheader("Deep enrichment")
            st.write(f"**{len(ss.sl_selected)}** selected. Deep enrichment reuses everything already collected and only "
                     "fetches what is missing: more of their messages, and thread context.")
            use_ai = st.checkbox("Add an AI summary of each person's messages (OpenAI; stored separately, not scored)",
                                 value=False, disabled=not os.getenv("OPENAI_API_KEY"), key="sl_use_ai")
            if st.button("Run deep enrichment on selected", type="primary", disabled=not ss.sl_selected or ss.sl_demo, key="sl_deep"):
                client = make_client()
                bar, label = st.progress(0.0), st.empty()

                def cb2(frac, msg):
                    bar.progress(min(1.0, max(0.0, frac)), text=msg)
                    label.caption(msg)
                summ = ai.make_summarizer(ss.sl_jd_terms.get("title", "")) if use_ai else None
                try:
                    ss.sl_deep_report = deep_enrich(client, ss.sl_cache, ss.sl_cands, ss.sl_selected, ss.sl_jd_terms, S, cb2, summ)
                except SlackError as exc:
                    st.error(f"Slack stopped the enrichment: {exc.code}")
                persist()
            dr = ss.get("sl_deep_report")
            if dr:
                m = st.columns(5)
                m[0].metric("Candidates enriched", dr["candidates"])
                m[1].metric("New messages", dr["new_messages"])
                m[2].metric("Threads", dr["threads_fetched"], f"{dr['threads_reused']} reused")
                m[3].metric("Searches", dr["searches_run"], f"{dr['searches_reused']} reused")
                m[4].metric("Slack API calls", dr["api_calls"])
                if dr["threads_failed"]:
                    st.caption(f"{dr['threads_failed']} threads could not be read (private channel, not a member, or missing scope).")
                for e in dr["errors"]:
                    st.warning(e)

    # ------------------------------------------------------------------ 5. Final results
    with tab_res:
        if not ss.sl_cands:
            st.info("Nothing to show yet.")
        else:
            tbl = views.candidates_table(ss.sl_cands)
            any_deep = bool((tbl["status"] == "deep").any())
            f1, f2, f3, f4 = st.columns([1, 1, 2, 2])
            only_deep = f1.checkbox("Deeply enriched only", value=any_deep, key="sl_only_deep")
            min_score = f2.slider("Minimum score", 0, 100, 0, key="sl_min")
            all_skills = sorted({s_ for c in ss.sl_cands.values() for s_ in c["extracted_skills"]})
            skill_f = f3.multiselect("Must show skills", all_skills, key="sl_skill_f")
            text = f4.text_input("Search name / title / channel", key="sl_text")
            score = tbl["final_score"].fillna(tbl["initial_score"])
            view = tbl[(score >= min_score) & ((tbl["status"] == "deep") | (not only_deep))]
            if skill_f:
                view = view[view["skills"].apply(lambda s_: all(k in s_.split(", ") for k in skill_f))]
            if text:
                blob = view[["name", "title", "channels"]].fillna("").agg(" ".join, axis=1)
                view = view[blob.str.contains(text, case=False, regex=False)]
            sort_by = st.radio("Sort by", ["final / best score", "initial score", "change"], horizontal=True, key="sl_sort")
            if sort_by == "initial score":
                view = view.sort_values("initial_score", ascending=False)
            elif sort_by == "change":
                view = view.sort_values("change", ascending=False, na_position="last")
            st.write(f"**{len(view)}** candidates")
            st.dataframe(view[["name", "title", "status", "initial_score", "final_score", "change", "skills",
                               "topics", "channels", "helpful_threads"]], hide_index=True, width="stretch",
                         column_config={"final_score": st.column_config.ProgressColumn("final_score", min_value=0, max_value=100, format="%.1f"),
                                        "initial_score": st.column_config.ProgressColumn("initial_score", min_value=0, max_value=100, format="%.1f")})

            if len(view):
                st.subheader("Candidate profile")
                pick = st.selectbox("Candidate", list(view["slack_user_id"]), key="sl_pick_final",
                                    format_func=lambda u: f"{ss.sl_cands[u]['name']} — {ss.sl_cands[u]['title'] or 'no title'}")
                c = ss.sl_cands[pick]
                h1, h2 = st.columns([3, 2])
                with h1:
                    st.markdown(f"### {c['name']}  \n{c['title'] or '_no title on Slack profile_'}")
                    st.write(f"**Status:** {c['enrichment_status']} · **Skills:** {', '.join(c['extracted_skills']) or '—'}")
                    st.write(f"**Topics:** {', '.join(c['discussion_topics']) or '—'}  \n"
                             f"**Channels:** {', '.join('#' + n for n in c['relevant_channels'].values()) or '—'}")
                    if c["ai_analysis"]:
                        st.info("**AI summary** (generated by " + c["ai_analysis"].get("model", "a model") + ", not used in the score)\n\n"
                                + c["ai_analysis"].get("summary", ""))
                with h2:
                    comp = pd.DataFrame({"initial": c["initial_breakdown"], "final": c["final_breakdown"] or None})
                    comp.index = [COMPONENT_LABELS.get(i, i) for i in comp.index]
                    cols = st.columns(2)
                    cols[0].metric("Initial score", c["initial_score"])
                    cols[1].metric("Final score", c["final_score"] if c["final_score"] is not None else "—",
                                   (round(c["final_score"] - c["initial_score"], 1) if c["final_score"] is not None else None))
                    st.bar_chart(comp.dropna(axis=1, how="all"))
                st.write("**Skill-wise evidence**")
                ev = pd.DataFrame(views.evidence_rows(c, ss.sl_cache))
                st.dataframe(ev, hide_index=True, width="stretch",
                             column_config={"permalink": st.column_config.LinkColumn("open in Slack")}) if not ev.empty else st.caption("None.")
                if c["thread_analysis"]:
                    st.write("**Thread analysis**")
                    st.dataframe(pd.DataFrame(c["thread_analysis"].values()), hide_index=True, width="stretch")
                if c["thread_errors"]:
                    st.caption("Threads that could not be read: " + ", ".join(f"{k} ({v})" for k, v in c["thread_errors"].items()))

            st.subheader("Export")
            sub = {u: ss.sl_cands[u] for u in view["slack_user_id"]}
            summary, evidence = views.export_frames(sub, ss.sl_cache)
            x1, x2 = st.columns(2)
            x1.download_button("Download CSV", clean_df(summary).to_csv(index=False).encode("utf-8"),
                               "slack_candidates.csv", "text/csv", key="sl_dl_csv")
            buf = io.BytesIO()
            with pd.ExcelWriter(buf, engine="openpyxl") as xw:
                clean_df(summary).to_excel(xw, sheet_name="Candidates", index=False)
                clean_df(evidence).to_excel(xw, sheet_name="Evidence", index=False)
            x2.download_button("Download Excel", buf.getvalue(), "slack_candidates.xlsx",
                               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="sl_dl_xlsx")
            st.caption("Slack messages are workplace communications: use this only within your organisation's policies, "
                       "verify evidence before acting, and do not share exports beyond those who need them.")

