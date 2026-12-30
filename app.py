"""Streamlit UI:  streamlit run app.py"""
import io
import json
import os
from pathlib import Path

import pandas as pd
import streamlit as st

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from criteria import HARD_FILTER_INFO, default_criteria, save_criteria, with_defaults
from discovery.run_discovery import discover
from enrichment.enrich_selected import build_results, clean_df, enrich, load_raw
import storage
from github_api import GitHubClient
from jd.query_builder import build_queries, extract_signals, fetch_jd, llm_signals

st.set_page_config(page_title="GitHub Talent Discovery", layout="wide")

ss = st.session_state
ss.setdefault("criteria", default_criteria())
with_defaults(ss.criteria)          # a session started before new settings existed still gets them
ss.setdefault("jd_text", "")
ss.setdefault("queries", storage.load_queries()
              or {"user_queries": [], "repository_queries": [], "code_queries": []})
ss.setdefault("cands", storage.load_candidates())
ss.setdefault("repo_hits", storage.load_aux("repo_hits"))
ss.setdefault("raw", load_raw())
ss.setdefault("errors", [])


JD_TERMS_PATH = Path(__file__).resolve().parent / "data" / "jd_terms.json"


def load_jd_terms():
    try:
        return json.loads(JD_TERMS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_jd_terms():
    if ss.get("demo_mode"):       # demo data must never overwrite the user's saved JD terms
        return
    JD_TERMS_PATH.parent.mkdir(exist_ok=True)
    JD_TERMS_PATH.write_text(json.dumps(ss.jd_terms), encoding="utf-8")


def eff():
    """Standing settings (hard filters, weights, search) + the terms taken from the current JD."""
    c = dict(ss.criteria)
    jt = ss.jd_terms or {}
    c["skill_groups"] = jt.get("skill_groups", {})
    c["industry_terms"] = jt.get("industry_terms", [])
    c["seniority_terms"] = jt.get("seniority_terms", [])
    return c


def rebuild_queries():   # used as a button callback, so it may touch widget state
    set_queries(build_queries(ss.jd_terms, ss.criteria))


def sel_sig():
    c = ss.cands
    return tuple(c.loc[c["selected"], "username"]) if not c.empty else ()


def note_saved(what, path):
    st.caption(f"💾 Saved {what} → `{Path(path).relative_to(Path(__file__).resolve().parent)}`")


ss.setdefault("jd_terms", load_jd_terms())
ss.setdefault("jd_ver", 0)


if "results" not in ss and ss.raw and ss.jd_terms is not None:
    try:    # rebuild scored results from the saved profiles so tab 5 is not empty after a restart
        ss.results, ss.all_repos = build_results(ss.raw, ss.cands, eff())
    except Exception:
        pass


def make_client(fast=False):
    s = ss.criteria["search"]
    token = os.getenv("GITHUB_TOKEN")
    if not token:
        st.error("GITHUB_TOKEN is not set. Add it to the .env file next to app.py, then restart the app.")
        st.stop()
    interval = 0.3 if fast else s["min_seconds_between_search_requests"]
    return GitHubClient(token=token, timeout=s["request_timeout_seconds"],
                        min_interval=interval, max_retries=s["max_retries"])


def set_queries(queries):
    """Store queries AND push them into the text boxes' own state; boxes with a key
    ignore their `value=` after the first render, so they must be overwritten here."""
    ss.queries = queries
    for key, lines in queries.items():
        ss[f"q_{key}"] = "\n".join(lines)


def progress_cb(bar, label):
    def cb(frac, msg):
        bar.progress(min(1.0, max(0.0, frac)), text=msg)
        label.caption(msg)
    return cb


def load_demo():   # button callback: fills every tab with fake data (no keys needed)
    from demo import DEMO_JD_TERMS, SAMPLE_JD, demo_data
    ss.demo_mode = True           # nothing is written to disk while this is on
    ss.jd_text = SAMPLE_JD
    ss.raw, ss.cands = demo_data()
    ss.jd_terms = json.loads(json.dumps(DEMO_JD_TERMS))
    ss.jd_ver += 1
    save_jd_terms()
    set_queries(build_queries(ss.jd_terms, ss.criteria))
    ss.results, ss.all_repos = build_results(ss.raw, ss.cands, eff())


if ss.get("demo_mode"):
    st.warning("Demo mode: fake candidates are shown and nothing is saved or fetched. "
               "Refresh the page to go back to your own data.")
autosave = st.toggle("Auto-save results after every step", value=True, disabled=bool(ss.get("demo_mode")),
                     help="Discovery results and ticked candidates, enriched profiles and scored results are "
                          "written to the data/ folder. Everything is also restored when you reopen the app.")

tab_jd, tab_disc, tab_crit, tab_enrich, tab_res = st.tabs(
    ["1 · Job & queries", "2 · Discovery", "3 · Criteria", "4 · Enrich & filter", "5 · Final results"])

# ------------------------------------------------------------------ 1. JD
with tab_jd:
    st.subheader("Job description")
    url = st.text_input("Job posting link (optional)")
    c1, c2, c3 = st.columns([1, 2, 1], vertical_alignment="center")
    if c1.button("Fetch from link", disabled=not url):
        try:
            ss.jd_fetched = fetch_jd(url)
        except Exception as exc:
            ss.jd_fetched = ""
            st.error(f"Could not read that page: {exc}")
    if ss.get("jd_fetched"):
        c2.markdown(f":green[✅ JD fetched ({len(ss.jd_fetched):,} characters)]")
        if c3.button("Clear fetched JD"):
            ss.jd_fetched = ""
            st.rerun()
    ss.jd_text = st.text_area("…or paste the job description", ss.jd_text, height=260)
    jd_all = (ss.get("jd_fetched", "") + "\n" + ss.jd_text).strip()   # fetched text + anything pasted

    use_llm = st.checkbox("Use OpenAI to extract skills",
                          value=bool(os.getenv("OPENAI_API_KEY")),
                          help="Needs OPENAI_API_KEY in .env (optional OPENAI_MODEL). Much better than the built-in pattern "
                               "extractor. Sends the JD text to OpenAI.")
    if st.button("Generate queries", type="primary", disabled=not jd_all):
        try:
            if use_llm:
                with st.spinner("OpenAI is reading the job description…"):
                    sig = llm_signals(jd_all)
            else:
                sig = extract_signals(jd_all)
            ss.jd_terms = sig
            ss.jd_ver += 1                      # new editor keys, so old edits don't carry over
            save_jd_terms()
            set_queries(build_queries(sig, ss.criteria))
            if not sig["skill_groups"]:
                st.warning("No skills could be found in this JD. Check that the full text was pasted, "
                           "or use OpenAI extraction. You can also type skills on the Criteria tab.")
        except Exception as exc:
            st.error(f"Extraction failed: {exc}")

    if ss.jd_terms:
        jt = ss.jd_terms
        n_sk = sum(len(g["terms"]) for g in jt["skill_groups"].values())
        st.success(f"Read the JD ({jt['source']}): {n_sk} skills, {len(jt['industry_terms'])} industry terms, "
                   f"{len(jt['seniority_terms'])} seniority terms. Review and edit them on the "
                   "**Criteria** tab, then use the queries below.")
        st.subheader("Queries (editable, one per line)")
        for key, label in [("user_queries", "User search (bio / location)"),
                           ("repository_queries", "Repository search (topics)"),
                           ("code_queries", "Code search (literal strings)")]:
            ss.setdefault(f"q_{key}", "\n".join(ss.queries[key]))
            text = st.text_area(label, height=160, key=f"q_{key}")
            ss.queries[key] = [ln.strip() for ln in text.splitlines() if ln.strip()]
        st.caption("Tip: if you edit the JD terms or filters on the Criteria tab, use "
                   "'Rebuild queries' there to refresh these.")

    st.divider()
    st.button("Try with demo data (fake candidates, no keys needed)", on_click=load_demo)

# ------------------------------------------------------------------ 3. Criteria
with tab_crit:
    # ============ A. from the job description ============
    st.header("A · From the job description")
    if not ss.jd_terms:
        st.info("Nothing here yet. On the **Job & queries** tab, add a job description and click "
                "**Generate queries**. The skills, industry and seniority terms it asks for will appear here.")
    else:
        jt = ss.jd_terms
        st.caption(f"Read from the JD ({jt['source']}"
                   + (f", title: {jt['title']}" if jt.get("title") else "") + "). "
                   "Untick or edit anything that is wrong; candidates are scored against these terms and "
                   "they also drive the search queries.")
        ver = ss.jd_ver
        st.subheader("Skills")
        st.caption("A candidate matches a skill when it appears as a whole word in their bio, company, or the "
                   "name / description / topics of their own non-fork repos.")
        grows = [{"Include": g.get("enabled", True), "Group": name, "Skills (comma-separated)": ", ".join(g["terms"])}
                 for name, g in jt["skill_groups"].items()]
        ged = st.data_editor(pd.DataFrame(grows, columns=["Include", "Group", "Skills (comma-separated)"]),
                             hide_index=True, width="stretch", num_rows="dynamic", key=f"ed_sk_{ver}")
        groups = {}
        for _, r in ged.iterrows():
            name = str(r["Group"]).strip()
            if name and name != "nan":
                terms = [t.strip() for t in str(r["Skills (comma-separated)"]).split(",")
                         if t.strip() and t.strip() != "nan"]
                groups[name] = {"enabled": bool(r["Include"]), "terms": terms}
        jt["skill_groups"] = groups

        c1, c2, c3 = st.columns(3)
        for col, key, title, hint in [
                (c1, "industry_terms", "Industry / domain", "Words from the JD describing the field."),
                (c2, "seniority_terms", "Seniority", "Level words used in the title."),
                (c3, "languages", "Programming languages", "Used as a language filter in repo/code searches.")]:
            with col:
                st.subheader(title)
                st.caption(hint)
                ed = st.data_editor(pd.DataFrame({"term": jt[key]}, columns=["term"]), hide_index=True,
                                    num_rows="dynamic", width="stretch", key=f"ed_{key}_{ver}")
                jt[key] = [t.strip() for t in ed["term"].dropna().astype(str) if t.strip()]
        save_jd_terms()
        st.button("Rebuild queries from these terms", on_click=rebuild_queries,
                  help="Regenerates the queries on the first tab from the terms and filters above.")

    st.divider()
    # ============ B. standing filters ============
    st.header("B · Standing filters and score weights")
    st.caption("These do not depend on the job description. Switch any filter off to ignore it.")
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

    st.subheader("Score weights")
    desc = {"discovery_signals": "Found by more than one search type (user / repo / code)",
            "technical_skill_coverage": "JD skills found in the profile (full marks at 6, or all if the JD lists fewer)",
            "relevant_repository_evidence": "Recently active own repos that match skill terms (full at 5)",
            "industry_evidence": "JD industry terms found (full marks at 3, or all if fewer)",
            "seniority_evidence": "Any JD seniority word in bio / company / name",
            "recent_activity": "Pushed to an own repo within the activity window"}
    w = ss.criteria["scoring_weights"]
    wed = st.data_editor(
        pd.DataFrame([{"Component": k, "Points": v, "What it measures": desc.get(k, "")} for k, v in w.items()]),
        hide_index=True, width="stretch", disabled=["Component", "What it measures"], key="ed_w")
    ss.criteria["scoring_weights"] = {r["Component"]: float(r["Points"]) for _, r in wed.iterrows()}
    st.caption(f"Maximum score: {sum(ss.criteria['scoring_weights'].values()):g}. Parts the JD gave no terms for "
               "(e.g. no industry words) are left out and the rest are rescaled, so the maximum stays the same.")

    if st.button("Save standing filters to config/filters.yaml"):
        save_criteria(ss.criteria)
        st.success("Saved. (JD terms are kept per job in data/jd_terms.json, not in this file.)")

# ------------------------------------------------------------------ 2. Discovery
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
        df, repos, code, errs = discover(client, ss.queries, ss.criteria["search"], progress_cb(bar, label))
        ss.cands, ss.repo_hits, ss.errors = df, repos, errs
        ss.cands.insert(0, "selected", False)
        ss.code_hits = code
        if autosave and not ss.get("demo_mode"):
            note_saved("discovery results", storage.save_discovery(ss.cands, repos, code, ss.queries))
            ss.sel_saved = sel_sig()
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
        if autosave and not ss.get("demo_mode") and sel_sig() != ss.get("sel_saved"):     # ticks changed -> keep the saved file in sync
            storage.save_selection(ss.cands)
            ss.sel_saved = sel_sig()
        s1, s2 = st.columns(2)
        if s1.button("💾 Save a snapshot now", disabled=bool(ss.get("demo_mode"))):
            note_saved("snapshot", storage.save_discovery(ss.cands, ss.repo_hits, ss.get("code_hits"), ss.queries))
        s2.download_button("Download candidates (CSV)", ss.cands.to_csv(index=False).encode("utf-8"),
                           "discovery_candidates.csv", "text/csv")
    elif n:
        st.info("No results yet — click **Get results**.")

# ------------------------------------------------------------------ 4. Enrich & filter
with tab_enrich:
    st.subheader("Enrich selected candidates")
    sel = ss.cands[ss.cands["selected"]]["username"].tolist() if not ss.cands.empty else []
    have = [u for u in sel if u.lower() in ss.raw]
    st.write(f"{len(sel)} selected · {len(have)} already enriched · {len(ss.raw)} profiles stored locally.")
    e1, e2 = st.columns(2)
    if e1.button("Enrich selected", type="primary", disabled=not sel or bool(ss.get("demo_mode"))):
        client = make_client(fast=True)
        bar, label = st.progress(0.0), st.empty()
        ss.raw, errs = enrich(client, sel, ss.raw, progress_cb(bar, label))
        for e in errs:
            st.warning(e)
        note_saved("enriched profiles (all, incl. earlier runs)",
                   Path(__file__).resolve().parent / "data" / "enriched_raw.json")
    if e2.button("Re-fetch (ignore stored data)", disabled=not sel or bool(ss.get("demo_mode"))):
        client = make_client(fast=True)
        bar, label = st.progress(0.0), st.empty()
        ss.raw, errs = enrich(client, sel, ss.raw, progress_cb(bar, label), refetch=True)
        for e in errs:
            st.warning(e)

    st.subheader("Apply filters & scoring")
    st.caption("Uses the criteria on the Criteria tab. No API calls — edit the criteria and re-apply as often as you like.")
    if st.button("Apply filters"):
        ss.results, ss.all_repos = build_results(ss.raw, ss.cands, eff())
        st.success(f"Scored {len(ss.results)} candidates — see the Final results tab.")
        if autosave and not ss.get("demo_mode") and not ss.results.empty:
            note_saved("scored results", storage.save_results(ss.results, ss.all_repos))
    if "results" in ss and not ss.results.empty:
        r = ss.results
        m1, m2, m3 = st.columns(3)
        m1.metric("Scored", len(r))
        m2.metric("Eligible", int(r["eligible"].sum()))
        m3.metric("Rejected", int((~r["eligible"]).sum()))
        d1, d2 = st.columns(2)
        if d1.button("💾 Save a snapshot now", key="snap_results", disabled=bool(ss.get("demo_mode"))):
            note_saved("scored results", storage.save_results(ss.results, ss.all_repos))
        d2.download_button("Download scored results (CSV)", clean_df(r).to_csv(index=False).encode("utf-8"),
                           "scored_results.csv", "text/csv")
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
