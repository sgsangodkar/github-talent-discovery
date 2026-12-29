"""Fake data so the UI can be explored without a GitHub token. Not real people."""
import pandas as pd

SAMPLE_JD = """Senior Architect - Agentic AI / Generative AI
We are looking for a principal-level engineer to design multi-agent systems with LangGraph and AutoGen,
build RAG and GraphRAG pipelines on pgvector and Neo4j, evaluate LLMs with RAGAS and DeepEval, and serve
models with vLLM. LoRA/PEFT fine-tuning experience is a plus. Experience in healthcare, clinical or
life sciences settings is strongly preferred. Python required."""

DEMO_JD_TERMS = {
    "skill_groups": {
        "agents": {"enabled": True, "terms": ["langgraph", "autogen", "multi-agent"]},
        "retrieval": {"enabled": True, "terms": ["rag", "graphrag", "pgvector", "neo4j"]},
        "evaluation": {"enabled": True, "terms": ["ragas", "deepeval"]},
        "serving_and_tuning": {"enabled": True, "terms": ["vllm", "lora", "peft"]},
    },
    "industry_terms": ["healthcare", "clinical", "life sciences"],
    "seniority_terms": ["principal", "architect"],
    "languages": ["python"], "code_snippets": [],
    "title": "Senior Architect - Agentic AI / Generative AI", "source": "demo",
}

_P = [  # username, name, location, company, bio, followers, repos, created, repos list
    ("ada-rivera", "Ada Rivera", "Boston, United States", "@northwind-health",
     "Principal AI architect. LangGraph, GraphRAG, Neo4j. Clinical NLP.", 214, 48, "2014-03-02",
     [("clinical-graphrag", "GraphRAG over clinical notes with neo4j and pgvector", ["graphrag", "healthcare"], 88),
      ("agent-evals", "RAGAS and DeepEval harness for multi-agent workflows", ["llm-evaluation"], 41),
      ("langgraph-triage", "LangGraph multi-agent triage demo", ["langgraph"], 23)]),
    ("ben-okafor", "Ben Okafor", "Austin, TX, USA", "Acme Labs",
     "Tech lead, LLMOps. vLLM, Ray, Kubernetes. Previously pharma.", 96, 31, "2016-07-19",
     [("vllm-serving", "Production vLLM serving on Kubernetes", ["vllm", "llmops"], 57),
      ("lora-recipes", "PEFT / LoRA fine tuning recipes", ["peft", "lora"], 34)]),
    ("chen-wei", "Chen Wei", "San Jose, United States", "",
     "Staff engineer. RAG, hybrid search, Weaviate and Milvus.", 58, 22, "2018-02-11",
     [("hybrid-rag", "Hybrid search RAG benchmark", ["rag", "weaviate"], 19)]),
    ("dana-lopez", "Dana Lopez", "Berlin, Germany", "Freelance",
     "Senior engineer. LangChain and CrewAI agents.", 140, 60, "2015-05-30",
     [("crew-agents", "CrewAI agent templates", ["crewai"], 70)]),
    ("evan-park", "Evan Park", "Seattle, United States", "",
     "Web developer. React and Node.", 4, 3, "2022-09-01", []),
]


def demo_data():
    raw, cands = {}, []
    for i, (u, name, loc, comp, bio, fol, nrep, created, repos) in enumerate(_P):
        raw[u] = {
            "profile": {"login": u, "name": name, "location": loc, "company": comp, "bio": bio,
                        "followers": fol, "public_repos": nrep, "created_at": created + "T00:00:00Z",
                        "html_url": f"https://github.com/{u}", "type": "User",
                        "email": None, "blog": "", "twitter_username": None},
            "repos": [{"name": n, "full_name": f"{u}/{n}", "description": d, "topics": t,
                       "stargazers_count": s, "fork": False, "archived": False,
                       "pushed_at": "2026-12-10T00:00:00Z", "html_url": f"https://github.com/{u}/{n}",
                       "language": "Python"} for n, d, t, s in repos]}
        srcs = ["user", "repository", "code"][: 3 - (i % 3)]
        cands.append({"selected": i < 4, "username": u, "profile_url": f"https://github.com/{u}",
                      "discovery_sources": ";".join(srcs), "source_count": len(srcs),
                      "matched_queries": "langgraph in:bio ...", "matched_repositories": "", "matched_code": ""})
    return raw, pd.DataFrame(cands)
