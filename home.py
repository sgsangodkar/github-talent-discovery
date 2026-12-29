"""Switcher between the two separate tools.  Run:  streamlit run home.py   (or: python main.py ui)

GitHub talent search (app.py) and Slack talent search (slack_talent_search/app.py) are independent
pages with their own state and data; this file only provides the navigation between them."""
import streamlit as st

st.set_page_config(page_title="Talent search", layout="wide")

pages = [
    st.Page("app.py", title="GitHub talent search", icon=":material/code:", default=True, url_path="github"),
    st.Page("slack_talent_search/app.py", title="Slack talent search", icon=":material/forum:", url_path="slack"),
]
st.navigation(pages).run()
