"""Turn a job description (text or URL) into JD-specific terms and GitHub search queries.

Nothing here comes from a predefined skill list: terms are read from the JD itself,
either by OpenAI (best) or by a simple pattern-based extractor (no API needed, noisier).

JD terms shape (used by the app, the queries and the scoring):
  {"skill_groups": {name: {"enabled": bool, "terms": [str]}},
   "industry_terms": [str], "seniority_terms": [str], "languages": [str],
   "code_snippets": [str], "title": str, "source": "keywords" | "openai"}
"""
import json
import os
import re
from collections import Counter
from datetime import date, timedelta
from html.parser import HTMLParser

import requests

from criteria import hard
from evaluation.scoring import find_terms

# Generic vocabularies that describe the JD's *level* and *language*, not its subject matter.
# They are only used to recognise words the JD itself contains.
LEVEL_WORDS = ["intern", "junior", "senior", "staff", "principal", "lead", "architect",
               "director", "head of", "manager", "vp"]
LANGUAGES = ["python", "typescript", "javascript", "java", "golang", "rust", "c++", "c#",
             "scala", "kotlin", "ruby", "php", "swift"]
DEFAULT_OPENAI_MODEL = "gpt-4o"   # override with OPENAI_MODEL or the sidebar box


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


# ---------------------------------------------------------------- pattern-based extraction
_COMMON = {  # capitalised words that are not skills
    "we", "the", "a", "an", "and", "or", "our", "you", "your", "this", "that", "these", "those", "as",
    "in", "on", "at", "to", "for", "with", "of", "by", "from", "if", "it", "is", "are", "be", "will",
    "required", "qualifications", "preferred", "experience", "responsibilities", "requirements",
    "skills", "about", "role", "job", "team", "company", "benefits", "salary", "location", "remote",
    "years", "year", "strong", "good", "excellent", "ability", "knowledge", "understanding", "plus",
    "bachelor", "master", "degree", "phd", "united", "states", "america", "equal", "opportunity",
    "employer", "must", "should", "can", "have", "has", "who", "what", "how", "why", "when", "where",
    "senior", "junior", "principal", "staff", "lead", "manager", "director", "engineer", "developer",
    "architect", "monday", "tuesday", "wednesday", "thursday", "friday", "january", "february",
    "march", "april", "may", "june", "july", "august", "september", "october", "november", "december",
    "i", "us", "usa", "eeo", "ai", "etc", "apply", "please", "including", "such", "also", "other",
    "work", "working", "build", "design", "develop", "manage", "support", "help", "using", "use",
    "new", "all", "any", "more", "most", "well", "highly", "proven", "track", "record", "demonstrated",
}
_LIST_CUE = re.compile(
    r"(?:experience (?:with|in|using)|proficien(?:t|cy) (?:in|with)|knowledge of|familiar(?:ity)? with|"
    r"expertise in|such as|including|e\.g\.,?|using|stack:?|technologies:?|tools:?)\s+([^.\n;:()]{3,160})",
    re.I)


def _clean(term: str) -> str:
    return re.sub(r"\s+", " ", term.strip(" \t-•*·,.;:()[]\"'")).strip()


def _tech_tokens(text: str) -> Counter:
    """Tokens that look like technology names: CamelCase, ACRONYMS, names with digits or
    symbols (Neo4j, C++, Node.js), and capitalised words that appear mid-sentence."""
    counts = Counter()
    for m in re.finditer(r"[A-Za-z][A-Za-z0-9+#./\-]*[A-Za-z0-9+#]|[A-Za-z]", text):
        tok = m.group(0).strip("./-")
        if len(tok) < 2 or tok.lower() in _COMMON:
            continue
        start = m.start()
        before = text[max(0, start - 3):start]
        sentence_start = start == 0 or bool(re.search(r"(?:^|[\n.!?•*\-]\s*)$", before)) or before.strip() == ""
        looks_tech = (
            bool(re.search(r"\d", tok)) or bool(re.search(r"[+#]", tok)) or "." in tok[1:-1]
            or bool(re.search(r"[a-z][A-Z]", tok))               # CamelCase: LangChain, PyTorch
            or (tok.isupper() and 2 <= len(tok) <= 6)             # RAG, SQL, AWS
            or (tok[0].isupper() and not sentence_start)          # Kubernetes, Python mid-sentence
        )
        if looks_tech:
            counts[tok] += 1
    return counts


def _list_terms(text: str) -> list:
    """Items from phrases like 'experience with X, Y and Z'."""
    out = []
    for m in _LIST_CUE.finditer(text):
        for item in re.split(r",|/|\band\b|\bor\b|&", m.group(1)):
            item = _clean(item)
            words = item.split()
            if 1 <= len(words) <= 3 and item.lower() not in _COMMON and len(item) > 2:
                out.append(item)
    return out


def _industry_phrases(text: str) -> list:
    pats = [r"(?:in|within|across) the ([A-Za-z\- ]{3,40}?) (?:industry|sector|domain|space)",
            r"([A-Za-z\-]+(?: [A-Za-z\-]+)?) (?:industry|sector) experience",
            r"experience in ([A-Za-z\-]+(?: [A-Za-z\-]+)?) (?:settings|environments|organizations)"]
    found = []
    for p in pats:
        for m in re.finditer(p, text, re.I):
            t = _clean(m.group(1)).lower()
            if t and t not in _COMMON:
                found.append(t)
    return found


def _dedupe(items):
    seen, out = set(), []
    for t in items:
        k = t.lower()
        if k and k not in seen:
            seen.add(k)
            out.append(t)
    return out


def extract_signals(jd_text: str, max_terms: int = 25) -> dict:
    """Pattern-based extraction. Noisy by design: untick or edit terms on the Criteria tab."""
    counts = _tech_tokens(jd_text)
    ranked = [t for t, _ in counts.most_common()]
    listed = _list_terms(jd_text)
    terms = _dedupe([t.lower() if t.islower() or " " in t else t for t in listed + ranked])
    parts = {w.lower() for t in terms if " " in t for w in t.split()}   # 'spring boot' -> drop 'Spring', 'Boot'
    terms = [t for t in terms if " " in t or t.lower() not in parts][:max_terms]
    head = jd_text[:300]
    languages = [l for l in find_terms(jd_text, LANGUAGES)]
    if re.search(r"\bGo\b(?! to)", jd_text):
        languages.append("go")
    return {
        "skill_groups": {"jd_skills": {"enabled": True, "terms": terms}} if terms else {},
        "industry_terms": _dedupe(_industry_phrases(jd_text)),
        "seniority_terms": find_terms(head, LEVEL_WORDS),
        "languages": _dedupe(languages),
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


# ---------------------------------------------------------------- OpenAI extraction
def llm_signals(jd_text: str, api_key: str | None = None, model: str | None = None) -> dict:
    """Let an OpenAI model read the JD and return the skills, industry and seniority it asks for."""
    from openai import OpenAI  # imported lazily so the app works without the package
    client = OpenAI(api_key=api_key) if api_key else OpenAI()   # falls back to OPENAI_API_KEY
    prompt = (
        "Extract GitHub-searchable hiring signals from this job description. Use only what the "
        "description asks for; do not add skills it does not mention.\n"
        "Return ONLY a JSON object with keys:\n"
        '  "title": job title,\n'
        '  "skill_groups": object mapping a short snake_case group name to a list of 1-8 lowercase '
        "technology/skill terms people would write in a GitHub bio or repo description,\n"
        '  "industry_terms": list of domain/industry words the role mentions (may be empty),\n'
        '  "seniority_terms": list of level words in the title (e.g. "principal", "architect"),\n'
        '  "languages": list of programming languages,\n'
        '  "code_snippets": up to 6 literal strings likely to appear in source code of someone with these '
        'skills (e.g. "from langgraph", "StateGraph").\n\n'
        "JOB DESCRIPTION:\n" + jd_text[:15000]
    )
    resp = client.chat.completions.create(
        model=model or os.getenv("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL,
        messages=[{"role": "user", "content": prompt}],
        response_format={"type": "json_object"},
    )
    text = resp.choices[0].message.content or ""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("The model did not return JSON.")
    data = json.loads(m.group(0))
    out = {"skill_groups": {}, "industry_terms": [], "seniority_terms": [], "languages": [],
           "code_snippets": [], "title": str(data.get("title", "")), "source": "openai"}
    for k, v in (data.get("skill_groups") or {}).items():
        if isinstance(v, list) and v:
            out["skill_groups"][str(k)] = {"enabled": True, "terms": [str(t).lower() for t in v][:8]}
    for k in ("industry_terms", "seniority_terms", "languages", "code_snippets"):
        v = data.get(k) or []
        out[k] = [str(t) for t in v] if isinstance(v, list) else []
    return out


# ---------------------------------------------------------------- build queries
def _q(term: str) -> str:
    return f'"{term}"' if " " in term else term


def build_queries(jd_terms: dict, criteria: dict, max_user=12, max_repo=12, max_code=8) -> dict:
    """Create user / repository / code queries from the JD terms, using the standing-filter
    values (followers, repos, creation date, location, activity window) from the criteria."""
    by_group = [list(g["terms"]) for g in jd_terms["skill_groups"].values() if g.get("enabled", True)]
    terms = []                      # interleave groups so one group doesn't take every slot
    while any(by_group):
        for ts in by_group:
            if ts:
                t = ts.pop(0)
                if t.lower() not in [x.lower() for x in terms]:
                    terms.append(t)

    quals = ["in:bio"]
    en, loc = hard(criteria, "location_terms")
    _, in_search = hard(criteria, "location_in_search")
    if en and loc and in_search:          # off by default: it would exclude profiles that say only "Florida"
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

    user_q = [f"{_q(t)}{suffix}" for t in terms]
    for s in jd_terms["seniority_terms"][:3]:
        for t in terms[:3]:
            user_q.append(f"{_q(s)} {_q(t)}{suffix}")
    for ind in jd_terms["industry_terms"][:3]:
        for t in terms[:2]:
            user_q.append(f"{_q(ind)} {_q(t)}{suffix}")

    en, days = hard(criteria, "active_within_days")
    pushed = f" pushed:>{(date.today() - timedelta(days=int(days))).isoformat()}" if en else ""
    lang = f" language:{jd_terms['languages'][0]}" if jd_terms["languages"] else ""
    repo_q = []
    for t in terms:
        topic = re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")
        if topic:
            repo_q.append(f"topic:{topic} stars:>5{lang}{pushed}")
    for t in terms:
        if " " not in t:
            repo_q.append(f"{t}{lang} stars:>10{pushed}")

    code_q = [f'"{snip}"{lang}' for snip in jd_terms.get("code_snippets", [])]
    for t in terms:
        if " " not in t:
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
