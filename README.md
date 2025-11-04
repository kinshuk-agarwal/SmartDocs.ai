SmartDocs AI – Enterprise Knowledge Assistant
============================================

Overview
--------
SmartDocs AI is a FastAPI-powered Retrieval-Augmented Generation (RAG) service with a minimal Streamlit UI. Upload PDFs/TXT/CSV and ask natural-language questions; responses are grounded with a persistent Chroma vector store and OpenAI embeddings/LLM via LangChain.

Features
--------
- Upload multiple documents and index them
- Ask questions with context-aware answers (RAG)
- Track sources of retrieved chunks
- Streamlit UI for quick demo
- Dockerized backend

Architecture
------------
- `main.py`: FastAPI app exposing `/add_docs` and `/ask`
- `rag_pipeline.py`: loading, chunking, retrieval QA
- `vector_store.py`: persistent Chroma store w/ OpenAIEmbeddings
- `agent_tools.py`: example LangChain tools (summarizer, ticket generator)
- `ui/app.py`: Streamlit UI for uploads + Q&A

Prerequisites
-------------
- Python 3.10+
- An OpenAI API key
- (Optional) Docker Desktop

Environment Setup
-----------------
1. Create a `.env` file in the project root with:

   ```
   OPENAI_API_KEY=sk-...your-key...
   # optional overrides
   # DATA_DIR=data
   # VECTOR_PERSIST_DIR=vector_store
   ```

2. Create and activate a virtual environment, then install deps:

   ```bash
   python -m venv .venv
   .venv\Scripts\activate  # Windows PowerShell
   pip install -r requirements.txt
   ```

Run Backend (Dev)
-----------------
```bash
uvicorn smartdocs_ai.main:app --reload --host 0.0.0.0 --port 8000
```

Test the API
------------
Upload files:

```bash
curl -X POST "http://localhost:8000/add_docs" \
  -H "accept: application/json" \
  -H "Content-Type: multipart/form-data" \
  -F "files=@sample.pdf" -F "files=@notes.txt"
```

Ask a question:

```bash
curl -G "http://localhost:8000/ask" --data-urlencode "query=What are the key points?" --data-urlencode "k=3"
```

Run Streamlit UI
----------------
```bash
streamlit run smartdocs_ai/ui/app.py
```

Docker
------
Build and run:

```bash
docker build -t smartdocs-ai .
docker run -p 8000:8000 --env-file .env -v %cd%\vector_store:/app/vector_store smartdocs-ai
```

OpenAPI Docs
------------
Browse interactive docs at:

```
http://localhost:8000/docs
```

Notes & Tips
------------
- Ensure your `.env` is available to the backend process
- On Windows with PowerShell, use quoted paths for `-v` volume mounts if needed
- If you change models, update `rag_pipeline.py` and `agent_tools.py`

Stretch Goal: Clustering
------------------------
Add a KMeans clustering endpoint over embedded chunks to summarize categories.

