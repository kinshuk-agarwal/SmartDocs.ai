import io
import streamlit as st
import requests


API_URL = "http://localhost:8000"

st.title("🧠 SmartDocs AI - Enterprise Knowledge Assistant")

uploaded_files = st.file_uploader(
    "Upload documents (.pdf, .txt, .md, .csv)", accept_multiple_files=True
)

if st.button("Upload"):
    if not uploaded_files:
        st.warning("Please select at least one file.")
    else:
        files = []
        for f in uploaded_files:
            # Convert to bytes for requests
            file_bytes = f.getvalue()
            files.append(("files", (f.name, io.BytesIO(file_bytes), "application/octet-stream")))
        with st.spinner("Uploading and indexing..."):
            resp = requests.post(f"{API_URL}/add_docs", files=files, timeout=120)
        if resp.ok:
            st.success(resp.json())
        else:
            st.error(resp.text)

query = st.text_input("Ask a question about your docs:")
top_k = st.slider("Top K", 1, 8, 3)
if st.button("Ask"):
    if not query.strip():
        st.warning("Enter a question first.")
    else:
        with st.spinner("Thinking..."):
            resp = requests.get(f"{API_URL}/ask", params={"query": query, "k": top_k}, timeout=120)
        if resp.ok:
            data = resp.json()
            st.markdown("**Answer:**")
            st.write(data.get("answer"))
            st.markdown("**Sources:**")
            st.write(data.get("sources"))
        else:
            st.error(resp.text)

