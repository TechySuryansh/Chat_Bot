import logging

import streamlit as st

from backend.rag_utils import clear_documents, ingest_document
from backend.security import MAX_PERSONA, MAX_UPLOAD, WorkspaceError

logger = logging.getLogger(__name__)
owner = st.session_state.owner

st.title("Preferences")
st.subheader("Documents")
st.caption("Upload an unencrypted PDF up to 8 MB. Indexed PDFs are available in this workspace until the app restarts.")
pdf = st.file_uploader("Choose a PDF", type=["pdf"], max_upload_size=MAX_UPLOAD // (1024 * 1024))
upload, clear = st.columns(2)
if upload.button("Index PDF", type="primary", disabled=pdf is None):
    with st.spinner("Indexing your PDF…"):
        try:
            ingest_document(owner, pdf.getvalue(), pdf.name)
        except WorkspaceError as error:
            st.error(str(error))
        except Exception:
            logger.exception("Document ingestion failed")
            st.error("Could not index this PDF. Try again shortly.")
        else:
            st.success("Your PDF is ready to use in chat.")
if clear.button("Clear indexed PDFs"):
    clear_documents(owner)
    st.success("Indexed PDFs cleared.")

st.divider()
st.subheader("Response style")
with st.form("response_style"):
    persona = st.text_area(
        "Describe how you want Nexa to respond",
        value=st.session_state.get("persona", ""),
        max_chars=MAX_PERSONA,
        placeholder="For example, keep replies concise.",
    )
    if st.form_submit_button("Save preferences"):
        st.session_state.persona = persona.strip()
        st.success("Response style saved for this session.")
