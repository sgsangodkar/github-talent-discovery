# Slack Talent Search

Finds people by what they discuss in Slack. It is separate from the GitHub tool: its own page, its own
session state (`sl_*` keys), its own data folder (`data/slack/`) and its own settings (`settings.yaml`).

## Run

```powershell
python main.py ui      # opens a switcher: GitHub talent search | Slack talent search
python main.py slack   # Slack page only (same as: streamlit run slack_talent_search/app.py)
```

Click **Try a demo workspace** on the Slack page to see the whole flow with fake people and no token.

## Setup

1. Create a Slack app in your workspace and add these **user token** scopes (bot tokens cannot search):

   | Purpose | Scopes |
   |---|---|
   | Search public channels | `search:read.public` |
   | Search private channels / group DMs (optional) | `search:read.private`, `search:read.mpim` |
   | Names and job titles | `users:read`, `users.profile:read` |
   | Thread replies (deep enrichment) | `channels:history` (+ `groups:history` for private channels) |

   Email scope is not requested. Direct messages are never searched.
2. Install the app and put the token in `.env`: `SLACK_USER_TOKEN=xoxp-...`
3. Optional: `OPENAI_API_KEY` for JD extraction and the AI summary.

## Workflow

1. **Job & queries** – paste or fetch a JD; terms come only from the JD; queries are editable.
2. **Criteria** – edit JD terms, search settings and score weights.
3. **Discovery** – one step: search, group by author, fetch profiles, extract skills with supporting messages, initial score.
4. **Candidates & deep enrichment** – choose people; deep enrichment adds their other messages and thread context.
5. **Final results** – ranking, initial vs final score, evidence per skill, filters, CSV/Excel export.

## Design notes

- **Cache first.** Messages, searches, threads and profiles are stored once in `data/slack/*.json`
  and reused across steps, reruns and restarts. Raw evidence is stored separately from derived fields;
  AI summaries live in `ai_analysis` and are never scored.
- **Incremental.** Deep enrichment only fetches what is missing (searches not run, threads not read).
- **Scoring** looks at distinct JD skills, substantive messages (capped), topic breadth, title match
  (only if a title exists), channel relevance (capped) and, after deep enrichment, helpful thread replies.
  Message volume, reactions and posting frequency are never used. Parts that do not apply are dropped
  and the rest rescaled, so a final score can be lower than the initial one when thread evidence is thin.
- **Privacy.** Public channels by default. Only what the token owner can see is searchable. Slack
  retention and admin approval limit results. Treat exports as workplace data.

## Limitations

- Search is keyword based; it finds people who wrote about a term, not everyone who knows it.
- Per-author search (`from:`) is best effort; results are always re-filtered by author.
- New non-Marketplace apps may be limited to 1 `conversations.replies` call per minute; set
  `replies_page_size: 15` in `settings.yaml` and keep the thread count low. Hitting the limit stops
  thread fetching for that run and records it.
- Not yet tested against a live workspace; the API code is covered by mocked tests only.

## Tests

```powershell
python -m unittest discover -s slack_talent_search/tests -t . -v
```
