"""Turn a job description (text or URL) into GitHub search queries + suggested criteria."""
import json
import os
import re
from datetime import date, timedelta
from html.parser import HTMLParser

import requests

from criteria import hard
from evaluation.scoring import find_terms

LANGUAGES = ["python", "typescript", "javascript", "java", "go", "rust", "c++", "c#", "scala", "kotlin"]
LLM_MODEL = "claude-opus-5-6"


# ---------------------------------------------------------------- fetch JD
class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "nav", "footer"}

    def __init__(self):
        super().__init__()
        self.parts, self._skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        if tag in {"br", "p", "li", "div", "h1", "h2", "h3", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def fetch_jd(url: str, timeout: int = 20) -> str:
    """Download a job posting and return its visible text. Many job boards (LinkedIn,
    Workday, ...) block scrapers or render with JavaScript; if so, paste the text instead."""
    if not re.match(r"^https?://", url):
        raise ValueError("URL must start with http:// or https://")
    resp = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0 (JD reader)"})
    resp.raise_for_status()
    parser = _TextExtractor()
    parser.feed(resp.text)
    text = re.sub(r"[ \t]+", " ", "".join(parser.parts))
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    if len(text) < 200:
        raise ValueError("Page returned very little text (likely login-walled or JS-rendered). "
                         "Paste the job description instead.")
    return text


# ---------------------------------------------------------------- extract signals
def extract_signals(jd_text: str, criteria: dict) -> dict:
    """Match the JD against the vocabulary already in the criteria (no LLM)."""
    groups = {}
    for name, g in criteria["skill_groups"].items():
        found = find_terms(jd_text, g.get("terms", []))
        if found:
            groups[name] = found
    return {
        "skill_groups": groups,
        "industry_terms": find_terms(jd_text, criteria.get("industry_terms", [])),
        "seniority_terms": find_terms(jd_text, criteria.get("seniority_terms", [])),
        "languages": find_terms(jd_text, LANGUAGES),
        "code_snippets": [],
        "title": _guess_title(jd_text),
        "source": "keywords",
    }


def _guess_title(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if 5 < len(line) < 90:
            return line
    return ""


def llm_signals(jd_text: str, criteria: dict, api_key: str | None = None) -> dict:
    """Optional: let Claude read the JD and extract skills the keyword list doesn't know."""
    import anthropic  # imported lazily so the app works without it
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    known = {k: v.get("terms", []) for k, v in criteria["skill_groups"].items()}
    prompt = (
        "Extract GitHub-searchable hiring signals from this job description.\n"
        "Return ONLY a JSON object with keys:\n"
        '  "title": job title,\n'
        '  "skill_groups": object mapping a short snake_case group name to a list of 1-8 lowercase '
        "technology/skill terms people would write in a GitHub bio or repo description "
        "(reuse these existing group names when they fit: " + ", ".join(known) + "),\n"
        '  "industry_terms": list of domain/industry words,\n'
        '  "seniority_terms": list of title words (e.g. "principal", "architect"),\n'
        '  "languages": list of programming languages,\n'
        '  "code_snippets": up to 6 literal strings likely to appear in source code of someone with these '
        'skills (e.g. "from langgraph", "StateGraph", "LoraConfig").\n\n'
        "JOB DESCRIPTION:\n" + jd_text[:15000]
    )
    resp = client.messages.create(
        model=LLM_MODEL, max_tokens=4000,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": prompt}],
    )
    text = next((b.text for b in resp.content if b.type == "text"), "")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("The model did not return JSON.")
    data = json.loads(m.group(0))
    out = {"skill_groups": {}, "industry_terms": [], "seniority_terms": [], "languages": [],
           "code_snippets": [], "title": data.get("title", ""), "source": "claude"}
    for k, v in (data.get("skill_groups") or {}).items():
        if isinstance(v, list):
            out["skill_groups"][str(k)] = [str(t).lower() for t in v][:8]
    for k in ("industry_terms", "seniority_terms", "languages", "code_snippets"):
        v = data.get(k) or []
        out[k] = [str(t) for t in v] if isinstance(v, list) else []
    return out


# ---------------------------------------------------------------- merge into criteria
def merge_into_criteria(criteria: dict, signals: dict) -> dict:
    """Add terms found in the JD that the criteria don't have yet. Returns new criteria."""
    import copy
    c = copy.deepcopy(criteria)
    for name, terms in signals["skill_groups"].items():
        g = c["skill_groups"].setdefault(name, {"enabled": True, "terms": []})
        have = {t.lower() for t in g["terms"]}
        g["terms"] += [t for t in terms if t.lower() not in have]
    for key in ("industry_terms", "seniority_terms"):
        have = {t.lower() for t in c[key]}
        c[key] += [t for t in signals[key] if t.lower() not in have]
    return c


# ---------------------------------------------------------------- build queries
def _q(term: str) -> str:
    return f'"{term}"' if " " in term else term


def build_queries(signals: dict, criteria: dict, max_user=12, max_repo=12, max_code=8) -> dict:
    """Create user / repository / code queries from the signals, using the hard-filter
    values (followers, repos, creation date, location) from the criteria."""
    # interleave groups so we don't spend every slot on one group
    by_group = [list(ts) for ts in signals["skill_groups"].values()]
    terms = []
    while any(by_group):
        for ts in by_group:
            if ts:
                t = ts.pop(0)
                if t.lower() not in [x.lower() for x in terms]:
                    terms.append(t)

    quals = ["in:bio"]
    en, loc = hard(criteria, "location_terms")
    if en and loc:
        quals.append(f'location:"{loc[0]}"')
    quals.append("type:user")
    en, v = hard(criteria, "min_followers")
    if en:
        quals.append(f"followers:>{int(v) - 1}")
    en, v = hard(criteria, "min_public_repos")
    if en:
        quals.append(f"repos:>{int(v) - 1}")
    en, v = hard(criteria, "account_created_before")
    if en:
        quals.append(f"created:<{v}")
    suffix = " " + " ".join(quals)

    user_q = []
    for t in terms:
        user_q.append(f"{_q(t)}{suffix}")
    for s in signals["seniority_terms"][:3]:
        for t in terms[:3]:
            user_q.append(f"{_q(s)} {_q(t)}{suffix}")
    for ind in signals["industry_terms"][:3]:
        for t in terms[:2]:
            user_q.append(f"{_q(ind)} {_q(t)}{suffix}")

    en, days = hard(criteria, "active_within_days")
    pushed = ""
    if en:
        pushed = f" pushed:>{(date.today() - timedelta(days=int(days))).isoformat()}"
    lang = f" language:{signals['languages'][0]}" if signals["languages"] else ""
    repo_q = []
    for t in terms:
        topic = re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")
        repo_q.append(f"topic:{topic} stars:>5{lang}{pushed}")
    for t in terms:
        if " " not in t:
            repo_q.append(f"{t}{lang} stars:>10{pushed}")

    code_q = []
    for snip in signals.get("code_snippets", []):
        code_q.append(f'"{snip}"{lang}')
    for t in terms:
        if " " not in t and len(code_q) < max_code:
            code_q.append(f'"{t}"{lang}')

    def dedupe(xs, n):
        seen, out = set(), []
        for x in xs:
            if x not in seen:
                seen.add(x)
                out.append(x)
        return out[:n]

    return {"user_queries": dedupe(user_q, max_user),
            "repository_queries": dedupe(repo_q, max_repo),
            "code_queries": dedupe(code_q, max_code)}


def llm_available() -> bool:
    if os.getenv("ANTHROPIC_API_KEY"):
        return True
    return False
