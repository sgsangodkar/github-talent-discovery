"""Streamlit UI:  streamlit run app.py"""
import io
import os
from pathlib import Path

import pandas as pd
import streamlit as st

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from criteria import HARD_FILTER_INFO, default_criteria, save_criteria
from discovery.run_discovery import discover
from enrichment.enrich_selected import build_results, clean_df, enrich, load_raw
from github_api import GitHubClient
from jd.query_builder import (build_queries, extract_signals, fetch_jd, llm_signals,
                              merge_into_criteria)

st.set_page_config(page_title="GitHub Talent Discovery", layout="wide")

ss = st.session_state
ss.setdefault("criteria", default_criteria())
ss.setdefault("jd_text", "")
ss.setdefault("signals", None)
ss.setdefault("queries", {"user_queries": [], "repository_queries": [], "code_queries": []})
ss.setdefault("cands", pd.DataFrame())
ss.setdefault("repo_hits", pd.DataFrame())
ss.setdefault("raw", load_raw())
ss.setdefault("errors", [])


def make_client(fast=False):
    s = ss.criteria["search"]
    token = ss.get("token") or os.getenv("GITHUB_TOKEN")
    if not token:
        st.error("Enter a GitHub token in the sidebar (or set GITHUB_TOKEN).")
        st.stop()
    interval = 0.3 if fast else s["min_seconds_between_search_requests"]
    return GitHubClient(token=token, timeout=s["request_timeout_seconds"],
                        min_interval=interval, max_retries=s["max_retries"])


def progress_cb(bar, label):
    def cb(frac, msg):
        bar.progress(min(1.0, max(0.0, frac)), text=msg)
        label.caption(msg)
    return cb


# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.header("Settings")
    ss["token"] = st.text_input("GitHub token", type="password",
                                value=ss.get("token", ""),
                                help="Or set GITHUB_TOKEN in .env. Never shared or saved by the app.")
    st.caption("Search requests")
    s = ss.criteria["search"]
    s["max_pages_per_query"] = st.number_input("Pages per query (100 results each)", 1, 10,
                                               int(s["max_pages_per_query"]))
    s["min_seconds_between_search_requests"] = st.number_input(
        "Seconds between search requests", 0.5, 10.0,
        float(s["min_seconds_between_search_requests"]), 0.5)
    st.divider()
    if st.button("Load demo data (no token needed)"):
        from demo import SAMPLE_JD, demo_data
        ss.jd_text = SAMPLE_JD
        ss.raw, ss.cands = demo_data()
        ss.signals = extract_signals(SAMPLE_JD, ss.criteria)
        ss.queries = build_queries(ss.signals, ss.criteria)
        ss.results, ss.all_repos = build_results(ss.raw, ss.cands, ss.criteria)
        st.rerun()
    st.caption("Optional: Claude reads the JD for better extraction.")
    ss["anthropic_key"] = st.text_input("Anthropic API key", type="password",
                                        value=ss.get("anthropic_key", ""),
                                        help="Or set ANTHROPIC_API_KEY. Without it, keyword matching is used.")

tab_jd, tab_crit, tab_disc, tab_enrich, tab_res = st.tabs(
    ["1 · Job & queries", "2 · Criteria", "3 · Discovery", "4 · Enrich & filter", "5 · Final results"])

# ------------------------------------------------------------------ 1. JD
with tab_jd:
    st.subheader("Job description")
    url = st.text_input("Job posting link (optional)")
    c1, c2 = st.columns([1, 5])
    if c1.button("Fetch from link", disabled=not url):
        try:
            ss.jd_text = fetch_jd(url)
            st.rerun()
        except Exception as exc:
            st.error(f"Could not read that page: {exc}")
    ss.jd_text = st.text_area("…or paste the job description", ss.jd_text, height=260)

    use_llm = st.checkbox("Use Claude to extract skills",
                          value=bool(ss.get("anthropic_key") or os.getenv("ANTHROPIC_API_KEY")),
                          help="Finds skills your keyword lists don't know. Sends the JD text to Anthropic.")
    if st.button("Generate queries", type="primary", disabled=not ss.jd_text.strip()):
        try:
            if use_llm:
                with st.spinner("Claude is reading the job description…"):
                    sig = llm_signals(ss.jd_text, ss.criteria, ss.get("anthropic_key") or None)
                kw = extract_signals(ss.jd_text, ss.criteria)
                for k, v in kw["skill_groups"].items():           # union with keyword matches
                    sig["skill_groups"].setdefault(k, [])
                    sig["skill_groups"][k] += [t for t in v if t not in sig["skill_groups"][k]]
            else:
                sig = extract_signals(ss.jd_text, ss.criteria)
            ss.signals = sig
            ss.queries = build_queries(sig, ss.criteria)
        except Exception as exc:
            st.error(f"Extraction failed: {exc}")

    if ss.signals:
        sig = ss.signals
        st.markdown(f"**Detected** ({sig['source']}): {sig['title']}")
        d1, d2, d3 = st.columns(3)
        d1.write("**Skills**")
        d1.markdown("\n".join(f"- **{k}**: {', '.join(v)}" for k, v in sig["skill_groups"].items())
                    or "none matched")
        d2.write("**Industry**")
        d2.write(", ".join(sig["industry_terms"]) or "none")
        d3.write("**Seniority / languages**")
        d3.write(", ".join(sig["seniority_terms"] + sig["languages"]) or "none")
        if st.button("Add detected terms to the criteria"):
            ss.criteria = merge_into_criteria(ss.criteria, sig)
            st.success("Added. See the Criteria tab.")

        st.subheader("Queries (editable, one per line)")
        for key, label in [("user_queries", "User search (bio / location)"),
                           ("repository_queries", "Repository search (topics)"),
                           ("code_queries", "Code search (literal strings)")]:
            text = st.text_area(label, "\n".join(ss.queries[key]), height=160, key=f"q_{key}")
            ss.queries[key] = [ln.strip() for ln in text.splitlines() if ln.strip()]
        st.caption("Tip: re-generate after changing criteria so followers/location/date qualifiers match.")

# ------------------------------------------------------------------ 2. Criteria
with tab_crit:
    st.subheader("Hard filters")
    st.caption("A candidate is *eligible* only if every enabled filter passes. "
               "Changes apply instantly on the Enrich & filter tab — no new API calls.")
    rows = []
    for key, (label, kind, desc) in HARD_FILTER_INFO.items():
        item = ss.criteria["hard_filters"][key]
        v = item["value"]
        rows.append({"Enabled": item["enabled"], "Filter": label,
                     "Value": ", ".join(v) if kind == "list" else str(v),
                     "What it does": desc, "_key": key})
    edited = st.data_editor(pd.DataFrame(rows), hide_index=True, width="stretch",
                            column_config={"_key": None},
                            disabled=["Filter", "What it does"], key="ed_hard")
    for _, r in edited.iterrows():
        key = r["_key"]
        kind = HARD_FILTER_INFO[key][1]
        item = ss.criteria["hard_filters"][key]
        item["enabled"] = bool(r["Enabled"])
        raw = str(r["Value"]).strip()
        try:
            item["value"] = (int(raw) if kind == "int" else
                             [t.strip() for t in raw.split(",") if t.strip()] if kind == "list" else
                             raw.lower() in ("true", "1", "yes") if kind == "bool" else raw)
        except ValueError:
            st.warning(f"'{raw}' is not a valid value for {HARD_FILTER_INFO[key][0]}; kept previous.")

    st.subheader("Skill groups")
    st.caption("A group counts when any of its terms appears as a whole word in the bio, company, "
               "or the name / description / topics of the candidate's own non-fork repos.")
    grows = [{"Enabled": g.get("enabled", True), "Group": name, "Terms (comma-separated)": ", ".join(g["terms"])}
             for name, g in ss.criteria["skill_groups"].items()]
    ged = st.data_editor(pd.DataFrame(grows), hide_index=True, width="stretch",
                         num_rows="dynamic", key="ed_groups")
    new_groups = {}
    for _, r in ged.iterrows():
        name = str(r["Group"]).strip()
        if name and name != "nan":
            terms = [t.strip() for t in str(r["Terms (comma-separated)"]).split(",") if t.strip()]
            new_groups[name] = {"enabled": bool(r["Enabled"]), "terms": terms}
    ss.criteria["skill_groups"] = new_groups

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Industry terms")
        ind = st.data_editor(pd.DataFrame({"term": ss.criteria["industry_terms"]}), hide_index=True,
                             num_rows="dynamic", width="stretch", key="ed_ind")
        ss.criteria["industry_terms"] = [t.strip() for t in ind["term"].dropna().astype(str) if t.strip()]
    with c2:
        st.subheader("Seniority terms")
        sen = st.data_editor(pd.DataFrame({"term": ss.criteria["seniority_terms"]}), hide_index=True,
                             num_rows="dynamic", width="stretch", key="ed_sen")
        ss.criteria["seniority_terms"] = [t.strip() for t in sen["term"].dropna().astype(str) if t.strip()]

    st.subheader("Score weights")
    desc = {"discovery_signals": "Found by more than one search type (user / repo / code)",
            "technical_skill_coverage": "Share of enabled skill groups matched",
            "relevant_repository_evidence": "Recently active own repos that match skill terms (full at 5)",
            "healthcare_industry_evidence": "Industry terms matched (full at 5)",
            "seniority_evidence": "Any seniority term in bio / company / name",
            "recent_activity": "Pushed to an own repo within the activity window"}
    w = ss.criteria["scoring_weights"]
    wed = st.data_editor(
        pd.DataFrame([{"Component": k, "Points": v, "What it measures": desc.get(k, "")} for k, v in w.items()]),
        hide_index=True, width="stretch", disabled=["Component", "What it measures"], key="ed_w")
    ss.criteria["scoring_weights"] = {r["Component"]: float(r["Points"]) for _, r in wed.iterrows()}
    st.caption(f"Maximum score: {sum(ss.criteria['scoring_weights'].values()):g}")

    if st.button("Save criteria to config/filters.yaml"):
        save_criteria(ss.criteria)
        st.success("Saved.")

# ------------------------------------------------------------------ 3. Discovery
with tab_disc:
    st.subheader("Find candidates")
    n = sum(len(v) for v in ss.queries.values())
    st.write(f"{n} queries ready "
             f"({len(ss.queries['user_queries'])} user, {len(ss.queries['repository_queries'])} repo, "
             f"{len(ss.queries['code_queries'])} code). Each query fetches up to "
             f"{ss.criteria['search']['max_pages_per_query']} page(s); search is rate-limited, so this can take a few minutes.")
    if st.button("Get results", type="primary", disabled=n == 0):
        client = make_client()
        bar, label = st.progress(0.0), st.empty()
        df, repos, _code, errs = discover(client, ss.queries, ss.criteria["search"], progress_cb(bar, label))
        ss.cands, ss.repo_hits, ss.errors = df, repos, errs
        ss.cands.insert(0, "selected", False)
    for e in ss.errors:
        st.warning(e)
    if not ss.cands.empty:
        st.write(f"**{len(ss.cands)} accounts found.** Tick the ones to enrich "
                 "(or use the buttons). Accounts found by several search types come first.")
        b1, b2, b3 = st.columns([1, 1, 4])
        top = b3.number_input("Select top N", 1, len(ss.cands), min(25, len(ss.cands)))
        if b1.button("Select all"):
            ss.cands["selected"] = True
        if b2.button("Clear"):
            ss.cands["selected"] = False
        if b3.button(f"Select top {top}"):
            ss.cands["selected"] = False
            ss.cands.loc[ss.cands.index[:int(top)], "selected"] = True
        ss.cands = st.data_editor(
            ss.cands, hide_index=True, width="stretch", height=500,
            column_config={"profile_url": st.column_config.LinkColumn("profile"),
                           "selected": st.column_config.CheckboxColumn("selected")},
            disabled=[c for c in ss.cands.columns if c != "selected"], key="ed_cands")
    elif n:
        st.info("No results yet — click **Get results**.")

# ------------------------------------------------------------------ 4. Enrich & filter
with tab_enrich:
    st.subheader("Enrich selected candidates")
    sel = ss.cands[ss.cands["selected"]]["username"].tolist() if not ss.cands.empty else []
    have = [u for u in sel if u.lower() in ss.raw]
    st.write(f"{len(sel)} selected · {len(have)} already enriched · {len(ss.raw)} profiles stored locally.")
    e1, e2 = st.columns(2)
    if e1.button("Enrich selected", type="primary", disabled=not sel):
        client = make_client(fast=True)
        bar, label = st.progress(0.0), st.empty()
        ss.raw, errs = enrich(client, sel, ss.raw, progress_cb(bar, label))
        for e in errs:
            st.warning(e)
    if e2.button("Re-fetch (ignore stored data)", disabled=not sel):
        client = make_client(fast=True)
        bar, label = st.progress(0.0), st.empty()
        ss.raw, errs = enrich(client, sel, ss.raw, progress_cb(bar, label), refetch=True)
        for e in errs:
            st.warning(e)

    st.subheader("Apply filters & scoring")
    st.caption("Uses the criteria on the Criteria tab. No API calls — edit the criteria and re-apply as often as you like.")
    if st.button("Apply filters"):
        ss.results, ss.all_repos = build_results(ss.raw, ss.cands, ss.criteria)
        st.success(f"Scored {len(ss.results)} candidates — see the Final results tab.")
    if "results" in ss and not ss.results.empty:
        r = ss.results
        m1, m2, m3 = st.columns(3)
        m1.metric("Scored", len(r))
        m2.metric("Eligible", int(r["eligible"].sum()))
        m3.metric("Rejected", int((~r["eligible"]).sum()))
        fails = r["failed_filters"].str.split(";").explode()
        fails = fails[fails.notna() & (fails != "")]
        if not fails.empty:
            st.write("**Most common reasons for rejection**")
            st.bar_chart(fails.value_counts())

# ------------------------------------------------------------------ 5. Results
with tab_res:
    if "results" not in ss or ss.results.empty:
        st.info("Run **Apply filters** on the previous tab to see results here.")
    else:
        r = ss.results
        f1, f2, f3 = st.columns([1, 1, 2])
        only_elig = f1.checkbox("Eligible only", True)
        min_score = f2.slider("Minimum score", 0, int(sum(ss.criteria["scoring_weights"].values())), 0)
        text = f3.text_input("Search name / bio / skills")
        view = r[(r["eligible"] | (not only_elig)) & (r["score"] >= min_score)]
        if text:
            blob = view[["username", "name", "bio", "company", "matched_skill_terms"]].fillna("").agg(" ".join, axis=1)
            view = view[blob.str.contains(text, case=False, regex=False)]
        st.write(f"**{len(view)}** candidates")
        cols = ["score", "eligible", "username", "name", "location", "company", "followers",
                "matched_skill_groups", "industry_evidence", "seniority_evidence", "profile_url"]
        st.dataframe(view[cols], hide_index=True, width="stretch",
                     column_config={"profile_url": st.column_config.LinkColumn("GitHub"),
                                    "score": st.column_config.ProgressColumn(
                                        "score", min_value=0,
                                        max_value=float(sum(ss.criteria["scoring_weights"].values())),
                                        format="%.1f")})

        st.subheader("Candidate detail")
        if not view.empty:
            pick = st.selectbox("Candidate", view["username"].tolist(),
                                format_func=lambda u: f"{u} — {view.set_index('username').loc[u, 'name'] or ''}")
            c = view.set_index("username").loc[pick]
            h1, h2 = st.columns([2, 1])
            with h1:
                st.markdown(f"### [{c['name'] or pick}]({c['profile_url']})  \n@{pick} · {c['location'] or 'no location'}"
                            f" · {c['company'] or 'no company'}")
                st.write(c["bio"] or "_No bio_")
                st.write(f"**Eligible:** {'✅ yes' if c['eligible'] else '❌ no'}"
                         + (f" — failed: {c['failed_filters']}" if c["failed_filters"] else ""))
                st.write("**Filter results**")
                for part in str(c["filter_details"]).split(" | "):
                    st.write(("✅ " if part.startswith("PASS") else "❌ ") + part[5:])
                st.write(f"**Skills:** {c['matched_skill_terms'] or '—'}")
                st.write(f"**Industry:** {c['industry_evidence'] or '—'}  \n**Seniority:** {c['seniority_evidence'] or '—'}")
                st.write("**Relevant recent repos**")
                for rp in (c["top_relevant_repos"] or "").split(" | "):
                    if rp:
                        name = rp.split(" ")[0]
                        st.markdown(f"- [{rp}](https://github.com/{name})")
            with h2:
                st.metric("Score", c["score"])
                st.write("Score breakdown")
                st.bar_chart(pd.Series({k[6:]: c[k] for k in c.index if k.startswith("score_")}))
                st.write(f"Followers {c['followers']} · Repos {c['public_repos']} · Since {c['created_at']}")
                st.write(f"Public email: {c['email_public'] or '—'}  \nWebsite: {c['website'] or '—'}")
            st.caption("Evidence is heuristic and self-reported. Verify before outreach, and respect GitHub's "
                       "terms (no unsolicited bulk recruiting messages) and applicable privacy law.")

        st.subheader("Export")
        x1, x2 = st.columns(2)
        x1.download_button("Download CSV", clean_df(view).to_csv(index=False).encode("utf-8"),
                           "candidates.csv", "text/csv")
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as xw:
            clean_df(view).to_excel(xw, sheet_name="Candidates", index=False)
            clean_df(ss.all_repos[ss.all_repos["username"].isin(view["username"])]).to_excel(
                xw, sheet_name="Repositories", index=False)
        x2.download_button("Download Excel", buf.getvalue(), "candidates.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
