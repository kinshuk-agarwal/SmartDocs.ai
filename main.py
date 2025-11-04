from typing import List

from fastapi import FastAPI, UploadFile, HTTPException, File
from fastapi.middleware.cors import CORSMiddleware

from .utils import load_environment
from .vector_store import vector_store_manager
from .clustering import summarize_clusters


load_environment()

from .rag_pipeline import ask_question, add_file_bytes

app = FastAPI(title="SmartDocs AI - Enterprise Assistant")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.post("/add_docs")
async def upload_docs(files: List[UploadFile] = File(...)):
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")
    uploaded = []
    for f in files:
        content = await f.read()
        try:
            name = add_file_bytes(f.filename, content)
            uploaded.append(name)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    return {"uploaded": uploaded}


@app.get("/ask")
async def ask(query: str, k: int = 3):
    if not query or not query.strip():
        raise HTTPException(status_code=400, detail="Query is required")
    answer, sources = ask_question(query.strip(), k=k)
    return {"query": query, "answer": answer, "sources": sources}


@app.get("/store_info")
async def store_info():
    return {"vectors": vector_store_manager.count()}


@app.get("/cluster_summary")
async def cluster_summary(k: int = 5, labels: int = 5):
    clusters = summarize_clusters(num_clusters=k, max_labels=labels)
    return {"clusters": clusters}

