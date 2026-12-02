import streamlit as st

from backend.security import list_threads

st.title("Account")
st.caption("Signed in with Google")
st.text(st.user.get("name", "Google user"))
if st.user.get("email"):
    st.text(st.user["email"])
st.metric("Saved conversations", len(list_threads(st.session_state.owner)))
