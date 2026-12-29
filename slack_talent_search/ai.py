"""Optional OpenAI summary of one candidate's messages. Output is stored apart from the rule-based fields
and is never used in scoring."""
import os
from datetime import datetime, timezone
from typing import Optional

from .skills import clean_text

DEFAULT_MODEL = "gpt-4o"


def make_summarizer(jd_title: str = "", api_key: Optional[str] = None, model: Optional[str] = None):
    def summarize(cand: dict, messages: list) -> dict:
        from openai import OpenAI
        client = OpenAI(api_key=api_key) if api_key else OpenAI()
        model_name = model or os.getenv("OPENAI_MODEL") or DEFAULT_MODEL
        excerpts = "\n".join(f"- [{m.get('channel_name') or m['channel_id']}] {clean_text(m['text'])[:500]}"
                             for m in messages[:25])
        prompt = (f"Role being hired: {jd_title or 'see skills'}. Below are Slack messages written by one person. "
                  "In 3-5 sentences describe the technical topics they discuss and how deeply, citing only what the "
                  "messages show. Do not guess seniority, employer or skills not visible in the text.\n\n" + excerpts)
        resp = client.chat.completions.create(model=model_name, messages=[{"role": "user", "content": prompt}])
        return {"summary": resp.choices[0].message.content or "", "model": model_name,
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "based_on_messages": min(len(messages), 25)}
    return summarize
