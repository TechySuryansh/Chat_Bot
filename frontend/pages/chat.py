import logging
import re

import streamlit as st

from backend.langgraph_backend import conversation, stream_chat
from backend.security import MAX_MESSAGE, WorkspaceError, list_threads

logger = logging.getLogger(__name__)
owner = st.session_state.owner
thread_id = st.session_state.get("thread_id")


def literal_label(text):
    return re.sub(r"([\\`*_{}\[\]()#!|<>])", r"\\\1", text)


st.sidebar.subheader("Conversations")
if st.sidebar.button("＋ New chat", type="primary", width="stretch"):
    st.session_state.pop("thread_id", None)
    st.rerun()

threads = list_threads(owner)
if not threads:
    st.sidebar.caption("Your chats will appear here.")
for thread in threads:
    if st.sidebar.button(literal_label(thread["title"]), key=thread["id"], width="stretch"):
        st.session_state.thread_id = thread["id"]
        st.rerun()

if thread_id:
    selected = next((item for item in threads if item["id"] == thread_id), None)
    st.title(literal_label(selected["title"]) if selected else "Conversation")
    for message in conversation(owner, thread_id):
        with st.chat_message(message["role"]):
            st.text(message["text"])
else:
    st.html("""
    <section class="nexa-hero">
      <p class="nexa-kicker">NEXA WORKSPACE</p>
      <h1>What are we<br>working on <em>today?</em></h1>
      <p>Start with a question, explore an idea, or bring a PDF into the conversation.</p>
    </section>
    """)
    st.caption("Upload a PDF from Preferences to ask questions about it.")

web = st.toggle("Web search", help="While enabled, each new message is sent to Bing for web search.")
message = st.chat_input("Message Nexa…", max_chars=MAX_MESSAGE)
if message and message.strip():
    message = message.strip()
    with st.chat_message("user"):
        st.text(message)
    with st.chat_message("assistant"):
        placeholder = st.empty()
        placeholder.text("Nexa is responding…")
        answer = ""
        try:
            for event in stream_chat(owner, thread_id, message, st.session_state.get("persona", ""), web):
                if "thread_id" in event:
                    st.session_state.thread_id = event["thread_id"]
                elif "notice" in event:
                    st.caption(event["notice"])
                elif "text" in event:
                    answer += event["text"]
                    placeholder.text(answer)
            if not answer:
                placeholder.info("Nexa returned an empty response. Try again.")
        except WorkspaceError as error:
            placeholder.error(str(error))
        except Exception:
            logger.exception("Chat generation failed")
            placeholder.error("The assistant is unavailable. Try again shortly.")
