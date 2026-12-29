"""Slack Talent Search page.  Run alone:  streamlit run slack_talent_search/app.py
(or through the GitHub/Slack switcher:  streamlit run home.py)"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

try:
    st.set_page_config(page_title="Slack Talent Search", layout="wide")
except st.errors.StreamlitAPIException:      # already set by the switcher (home.py)
    pass

from slack_talent_search.page import render

render()
