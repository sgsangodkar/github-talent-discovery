# EazyML GitHub Talent Discovery

A configurable discovery workflow for finding public GitHub accounts relevant to a
Senior Architect – Agentic AI / Generative AI role.

## Quick start (web UI)

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
python main.py ui
```

`python main.py ui` opens a switcher with two separate tools: **GitHub talent search** (this document) and
**Slack talent search** (see `slack_talent_search/README.md`; needs `SLACK_USER_TOKEN`, or use its built-in demo).

Put `GITHUB_TOKEN` in `.env`. Optional: `OPENAI_API_KEY` (and `OPENAI_MODEL`) lets an OpenAI model read the job description; without it a simpler pattern-based extractor is used.

Tabs: **1 Job & queries** (paste a JD or link → editable queries) · **2 Discovery** (Get results, pick
candidates) · **3 Criteria** (skills from the JD, plus standing filters and weights) · **4 Enrich & filter** (fetch profiles,
apply criteria — re-applying after edits needs no API calls) · **5 Final results** (details + CSV/Excel export).

The command-line flow below still works but uses `data/candidates.csv` and `config/search_queries.yaml`.

## Workflow (command line)

1. Run user, repository and code searches.
2. Aggregate and deduplicate account owners.
3. Review `data/candidates_for_review.csv`; set `selected=True` for candidates to enrich.
4. Fetch detailed public profile and repository data only for selected candidates.
5. Export an Excel shortlist with candidate, repository and scoring evidence sheets.

## Requirements

- Python 3.10+
- GitHub Personal Access Token
- Internet access to `api.github.com`

## Setup

```bash
python -m venv .venv
# Windows:
.venv\\Scripts\\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

Copy `.env.example` to `.env` and set `GITHUB_TOKEN`. The script does not automatically
load `.env`, so export the variable in your shell, or use the commands below.

macOS/Linux:
```bash
export GITHUB_TOKEN="YOUR_TOKEN"
```

Windows PowerShell:
```powershell
$env:GITHUB_TOKEN="YOUR_TOKEN"
```

## Run discovery

```bash
python main.py discover
```

Outputs:
- `data/candidates_for_review.csv`
- `data/repository_hits.csv`
- `data/code_hits.csv`

Open `data/candidates_for_review.csv`, set `selected` to `True` for candidates you want
to enrich, save, and run:

```bash
python main.py enrich
```

Output:
- `output/eazyml_github_candidate_shortlist.xlsx`
- `output/eazyml_github_candidates.csv`

## Configuration

Edit:
- `config/filters.yaml` for hard filters, scoring weights and request pacing.
- `config/search_queries.yaml` for search queries.

The current account criteria are:
- US location text in user searches (self-reported, not verified)
- at least 10 followers
- at least 5 public repositories
- account created before 2020-01-01
- at least one owned public repository pushed within the last 90 days

## Important GitHub API limitations

- Search API returns at most 1,000 results per individual query.
- Search rate limits are separate from core REST API limits.
- Code search requires authentication and can return incomplete or limited results.
- GitHub user search does not reliably expose job title, professional experience or industry.
- User location and bio are self-reported.
- Repository push activity is not proof of the account owner's personal activity.
- The public events endpoint is limited and should not be treated as a complete activity history.

This is a candidate discovery aid, not an automated hiring decision. Review evidence and
verify employment history, location, seniority and contact details independently.
