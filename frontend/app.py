from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import streamlit as st

from backend.security import WorkspaceError, principal


def run():
    st.set_page_config(page_title="Nexa · Chat workspace", page_icon="✦", layout="wide")
    st.html("""
    <style>
    [data-testid="stAppViewContainer"] {
        background: radial-gradient(ellipse at 55% 35%, #1a172c 0, transparent 60%), #10111a;
    }
    [data-testid="stSidebar"] {border-right: 1px solid #2c2d41;}
    .nexa-brand {font-weight: 750; letter-spacing: -.05em; font-size: 2rem; margin-bottom: .6rem;}
    .nexa-brand span, .nexa-kicker {color: #b5a3ff;}
    .nexa-kicker {font-size: .8rem; font-weight: 700; letter-spacing: .13em; margin: 0;}
    .nexa-hero {padding: clamp(1.5rem, 7vh, 4rem) 0 1.4rem;}
    .nexa-hero h1 {font-size: clamp(2.6rem, 6vw, 4.8rem); letter-spacing: -.07em;
        line-height: 1.05; padding: .2rem 0 .6rem;}
    .nexa-hero em {color: #b5a3ff; font-family: Georgia, serif; font-weight: 400;}
    </style>
    """)

    st.sidebar.html('<div class="nexa-brand"><span>✦</span> Nexa<span>.</span></div>')
    if not st.user.get("is_logged_in", False):
        st.html("""
        <section class="nexa-hero">
          <p class="nexa-kicker">NEXA WORKSPACE</p>
          <h1>What are we<br>working on <em>today?</em></h1>
          <p>Start with a question, explore an idea, or bring a PDF into the conversation.</p>
        </section>
        """)
        if st.button("Continue with Google", type="primary"):
            try:
                st.login()
            except Exception:
                st.error("Google sign-in is unavailable. Check the workspace authentication settings.")
        st.stop()

    try:
        owner = principal(dict(st.user))
    except WorkspaceError as error:
        st.error(str(error))
        if st.button("Sign out"):
            st.logout()
        st.stop()

    if st.session_state.get("owner") != owner:
        st.session_state.clear()
    st.session_state.owner = owner
    if st.sidebar.button("Sign out", width="stretch"):
        st.session_state.clear()
        st.logout()
    st.sidebar.divider()

    st.navigation([
        st.Page("pages/chat.py", title="Chat", icon=":material/chat_bubble:", default=True),
        st.Page("pages/profile.py", title="Account", icon=":material/person:"),
        st.Page("pages/settings.py", title="Preferences", icon=":material/tune:"),
    ]).run()


if __name__ == "__main__":
    run()
