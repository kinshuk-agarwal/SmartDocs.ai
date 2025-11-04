import os
from typing import List, Tuple

from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_community.document_loaders import PyPDFLoader, TextLoader, CSVLoader
from langchain_openai import ChatOpenAI
from langchain_community.chat_models import ChatOllama
from langchain.chains import RetrievalQA
from langchain_core.documents import Document

from .utils import get_data_dir
from .vector_store import vector_store_manager


SUPPORTED_EXTS = {".pdf", ".txt", ".md", ".csv"}


def _loader_for_path(path: str):
    ext = os.path.splitext(path)[-1].lower()
    if ext == ".pdf":
        return PyPDFLoader(path)
    if ext == ".csv":
        return CSVLoader(path)
    # default text-like
    return TextLoader(path, encoding="utf-8")


def _split_documents(documents: List[Document]) -> List[Document]:
    splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=100)
    return splitter.split_documents(documents)


def add_file_bytes(filename: str, file_bytes: bytes) -> str:
    """Persist uploaded file to disk, load, split, and add to vector store."""
    ext = os.path.splitext(filename)[-1].lower()
    if ext not in SUPPORTED_EXTS:
        raise ValueError(f"Unsupported file type: {ext}")

    data_dir = get_data_dir()
    dest_path = os.path.join(data_dir, filename)
    # Ensure unique filename to avoid clashes
    base, ext_only = os.path.splitext(dest_path)
    n = 1
    unique_path = dest_path
    while os.path.exists(unique_path):
        unique_path = f"{base}_{n}{ext_only}"
        n += 1

    with open(unique_path, "wb") as f:
        f.write(file_bytes)

    loader = _loader_for_path(unique_path)
    raw_docs = loader.load()
    for d in raw_docs:
        # Keep source path for traceability
        d.metadata = {**d.metadata, "source": unique_path}
    chunks = _split_documents(raw_docs)
    vector_store_manager.add_documents(chunks)
    return os.path.basename(unique_path)


def ask_question(query: str, k: int = 3) -> Tuple[str, List[str]]:
    retriever = vector_store_manager.as_retriever(k=k)
    llm_provider = os.getenv("LLM_PROVIDER", "openai").lower()
    if llm_provider == "ollama":
        model_name = os.getenv("OLLAMA_MODEL", "llama3")
        llm = ChatOllama(model=model_name, temperature=0)
    else:
        llm = ChatOpenAI(model=os.getenv("OPENAI_CHAT_MODEL", "gpt-4o-mini"), temperature=0)
    qa = RetrievalQA.from_chain_type(llm=llm, retriever=retriever)
    response = qa.invoke({"query": query})
    answer = response.get("result", "")
    src_docs = response.get("source_documents", [])
    sources = [d.metadata.get("source", "unknown") for d in src_docs]
    return answer, sources

