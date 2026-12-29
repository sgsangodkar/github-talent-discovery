"""Settings, paths and the Slack permissions this tool needs."""
import os
from pathlib import Path

import yaml

PACKAGE_DIR = Path(__file__).resolve().parent
ROOT = PACKAGE_DIR.parent
DATA_DIR = ROOT / "data" / "slack"            # git-ignored with the rest of data/
SETTINGS_PATH = PACKAGE_DIR / "settings.yaml"
TOKEN_ENV = "SLACK_USER_TOKEN"

# Minimum user-token scopes per feature (Slack Web API, checked Dec 2026).
# Bot tokens cannot be used: assistant.search.context needs an action_token for bots, and
# search.messages is user-token only.
SCOPES = {
    "search (public channels)": ["search:read.public"],
    "search (private channels, optional)": ["search:read.private"],
    "search (group DMs, optional)": ["search:read.mpim"],
    "legacy search backend only": ["search:read"],
    "user names and job titles": ["users:read", "users.profile:read"],
    "thread replies (deep enrichment)": ["channels:history", "groups:history (private channels, optional)"],
}


def load_settings(path: Path = SETTINGS_PATH) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def save_settings(settings: dict, path: Path = SETTINGS_PATH) -> None:
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(settings, f, sort_keys=False, allow_unicode=True)


def get_token() -> str | None:
    """Token from the environment (.env), else from Streamlit secrets (.streamlit/secrets.toml or the host's secret store)."""
    tok = os.getenv(TOKEN_ENV)
    if tok:
        return tok
    try:
        import streamlit as st
        return st.secrets.get(TOKEN_ENV) or None
    except Exception:          # no secrets file, or not running under Streamlit
        return None
