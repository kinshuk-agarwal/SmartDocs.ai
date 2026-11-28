"""Centralised application settings.

All environment variables are read here, once, instead of being scattered
across modules at import time. Relative paths are resolved against the
project root so the app behaves the same regardless of the working directory
it is launched from.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Index versions. Each index version gets its own Chroma collection so that a
# schema or embedding-model change never mutates an existing index in place:
#   (pre-0.1) LangChain default collection "langchain" under vector_store/
#   v1        Phase 0.1 collection, no relational records
#   v2        Phase 1 collection, every vector backed by SQL chunk/index rows
# Older collections are never opened by this code.
DEFAULT_INDEX_VERSION = "v2"
COLLECTION_PREFIX = "smartdocs_chunks"
DEFAULT_TENANT_ID = "default"

# Chunking modes. "parent_child" (default) stores section-sized parent chunks and
# paragraph-sized child chunks in SQL and embeds the children; "flat" is the
# Phase 0.1 character splitter, kept for compatibility.
CHUNKING_MODES = ("parent_child", "flat")
ANSWER_CONTEXT_MODES = ("parent", "child")
# "worker": uploads are queued and processed by `python -m smartdocs_ai.worker` (the normal setup;
#           needs a Chroma server, CHROMA_HOST, because two processes cannot share an embedded index);
# "inline": the API process runs the same worker code inside the request (one process, zero setup).
INGESTION_MODES = ("worker", "inline")
RETRIEVAL_STRATEGIES = ("adaptive", "semantic", "keyword", "hybrid")


def default_ingestion_mode(chroma_host: str | None) -> str:
    """INGESTION_MODE when it is not set: ``worker`` whenever a shared Chroma server is configured
    (the setup a worker needs), else ``inline`` - with an embedded index no worker could run, and
    uploads would stay queued forever. An explicit INGESTION_MODE always wins."""
    return "worker" if chroma_host else "inline"


def _resolve(path_value: str) -> Path:
    path = Path(path_value).expanduser()
    return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def _database_url(url: str) -> str:
    """Resolve a relative SQLite path against the project root."""
    prefix = "sqlite:///"
    if url.startswith(prefix) and not url.startswith(prefix + "/") and ":memory:" not in url:
        path = _resolve(url[len(prefix):])
        return f"{prefix}{path.as_posix()}"
    return url


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got {raw!r}") from exc


def _choice_env(name: str, default: str, choices: tuple[str, ...]) -> str:
    value = (os.getenv(name) or default).strip().lower()
    if value not in choices:
        raise ValueError(f"Environment variable {name} must be one of {', '.join(choices)}, got {value!r}")
    return value


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _list_env(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """Comma-separated list; "none" (or an empty value) means an empty list."""
    raw = os.getenv(name)
    if raw is None:
        return default
    items = tuple(dict.fromkeys(p.strip().lower() for p in raw.split(",") if p.strip()))
    return () if items in ((), ("none",)) else items


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    database_url: str
    auto_migrate: bool
    chroma_persist_dir: Path
    index_version: str
    chroma_collection: str
    tenant_id: str

    embeddings_provider: str
    hf_embed_model: str
    openai_embed_model: str

    llm_provider: str
    openai_chat_model: str
    ollama_model: str
    ollama_base_url: str | None

    max_upload_bytes: int
    max_files_per_request: int
    max_top_k: int

    chunk_size: int
    chunk_overlap: int

    embed_batch_size: int = 64
    embed_max_retries: int = 2
    embed_retry_backoff_seconds: float = 0.5

    # Parent-child chunking (sizes are approximate tokens; see smartdocs_ai.chunking).
    chunking_mode: str = "parent_child"
    parent_chunk_tokens: int = 2000
    parent_chunk_overlap_tokens: int = 0
    child_chunk_tokens: int = 400
    child_chunk_overlap_tokens: int = 50

    # Taxonomy seeding for a new tenant (starter templates, all editable afterwards).
    taxonomy_seed_templates: tuple[str, ...] = ("architectural", "operational", "security_and_compliance", "business")
    taxonomy_seed_document_types: bool = True

    # Chunk enrichment: clean extracted PDF text, merge tiny passages, prefix embedded text with
    # document/section context (the stored passage text stays canonical).
    pdf_text_cleanup: bool = True
    child_min_tokens: int = 60
    contextual_embeddings: bool = True

    # Answer context: "parent" expands each retrieved passage to its section (bounded), "child" uses
    # the passage only.
    answer_context: str = "parent"
    parent_context_max_tokens: int = 1000

    # Authentication (local accounts; sessions in an HttpOnly cookie).
    session_ttl_hours: int = 12
    session_idle_minutes: int = 120
    session_cookie_name: str = "smartdocs_session"
    session_cookie_secure: bool = False  # set true behind HTTPS
    self_signup: bool = True  # "Request access" on the sign-in page; accounts wait for admin approval
    login_max_failures: int = 5
    login_lockout_minutes: int = 5
    cors_origins: tuple[str, ...] = ()
    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None

    # Chroma server (client/server mode). None = embedded PersistentClient at chroma_persist_dir.
    chroma_host: str | None = None
    chroma_port: int = 8001

    # Background ingestion (see smartdocs_ai.worker).
    ingestion_mode: str = "worker"  # from_env: "worker" with CHROMA_HOST, else "inline" (default_ingestion_mode)
    ingestion_max_attempts: int = 3  # automatic attempts per job for transient failures
    ingestion_retry_backoff_seconds: float = 30.0  # doubled after every failed attempt
    # A claimed job's lease, renewed every third of it while the job is processed (LeaseKeeper); it only
    # lapses when its worker dies, and then another worker takes the job over after at most this long.
    worker_lease_seconds: int = 120
    worker_poll_seconds: float = 2.0

    # Retrieval: "adaptive" routes each query to keyword (BM25), semantic (dense) or hybrid (RRF)
    # retrieval (smartdocs_ai.hybrid). The others force one strategy, for diagnosis and evaluation.
    retrieval_strategy: str = "adaptive"
    # Evidence check before answering (smartdocs_ai.orchestration): a question is answered "no
    # sufficient evidence" when the retrieved passages contain fewer than this share of its key
    # terms AND the nearest passage is farther than this cosine distance. Both must hold, so a
    # paraphrase (far lexically, close in meaning) or a keyword match is still answered.
    evidence_min_term_coverage: float = 0.34
    evidence_max_distance: float = 0.65

    # Retrieval evaluation datasets (see smartdocs_ai.eval_dataset): one directory per dataset.
    eval_datasets_dir: Path = PROJECT_ROOT / "evaluation" / "datasets"

    @property
    def embedding_model_name(self) -> str:
        if self.embeddings_provider == "huggingface":
            return self.hf_embed_model
        return self.openai_embed_model

    @classmethod
    def from_env(cls) -> "Settings":
        visibility = (os.getenv("DOCUMENT_VISIBILITY") or "").strip().lower()
        if visibility not in ("", "owner"):
            # Domain-based visibility let classification decide access; it was removed so that only
            # explicit grants authorize. Fail loudly rather than silently change who sees what.
            raise ValueError(
                f"DOCUMENT_VISIBILITY={visibility!r} is no longer supported: document access comes only from "
                "uploader ownership, explicit allow/deny permissions and the per-member 'access to all "
                "documents' grant. Remove DOCUMENT_VISIBILITY from your environment."
            )
        legacy_dir = os.getenv("VECTOR_PERSIST_DIR")
        if legacy_dir and _resolve(legacy_dir).exists():
            logger.warning(
                "Legacy vector store found at %s; it is left untouched and is not "
                "used. Import its source files with `python -m smartdocs_ai.cli import-files`.",
                _resolve(legacy_dir),
            )
        index_version = os.getenv("INDEX_VERSION", DEFAULT_INDEX_VERSION)
        return cls(
            data_dir=_resolve(os.getenv("DATA_DIR", "data")),
            database_url=_database_url(os.getenv("DATABASE_URL", "sqlite:///storage/smartdocs.db")),
            auto_migrate=os.getenv("AUTO_MIGRATE", "true").strip().lower() in {"1", "true", "yes"},
            chroma_persist_dir=_resolve(os.getenv("CHROMA_PERSIST_DIR", "storage/chroma")),
            index_version=index_version,
            chroma_collection=os.getenv("CHROMA_COLLECTION") or f"{COLLECTION_PREFIX}_{index_version}",
            tenant_id=os.getenv("DEFAULT_TENANT_ID", DEFAULT_TENANT_ID),
            embeddings_provider=os.getenv("EMBEDDINGS_PROVIDER", "huggingface").lower(),
            hf_embed_model=os.getenv("HF_EMBED_MODEL", "sentence-transformers/all-MiniLM-L6-v2"),
            openai_embed_model=os.getenv("OPENAI_EMBED_MODEL", "text-embedding-3-small"),
            llm_provider=os.getenv("LLM_PROVIDER", "ollama").lower(),
            openai_chat_model=os.getenv("OPENAI_CHAT_MODEL", "gpt-4o-mini"),
            ollama_model=os.getenv("OLLAMA_MODEL", "llama3.2"),
            ollama_base_url=os.getenv("OLLAMA_BASE_URL") or None,
            max_upload_bytes=_int_env("MAX_UPLOAD_MB", 25) * 1024 * 1024,
            max_files_per_request=_int_env("MAX_FILES_PER_REQUEST", 20),
            max_top_k=_int_env("MAX_TOP_K", 20),
            chunk_size=_int_env("CHUNK_SIZE", 1000),
            chunk_overlap=_int_env("CHUNK_OVERLAP", 100),
            embed_batch_size=_int_env("EMBED_BATCH_SIZE", 64),
            embed_max_retries=_int_env("EMBED_MAX_RETRIES", 2),
            embed_retry_backoff_seconds=float(os.getenv("EMBED_RETRY_BACKOFF_SECONDS", "0.5")),
            chunking_mode=_choice_env("CHUNKING_MODE", "parent_child", CHUNKING_MODES),
            parent_chunk_tokens=_int_env("PARENT_CHUNK_TOKENS", 2000),
            parent_chunk_overlap_tokens=_int_env("PARENT_CHUNK_OVERLAP_TOKENS", 0),
            child_chunk_tokens=_int_env("CHILD_CHUNK_TOKENS", 400),
            child_chunk_overlap_tokens=_int_env("CHILD_CHUNK_OVERLAP_TOKENS", 50),
            taxonomy_seed_templates=_list_env(
                "TAXONOMY_SEED_TEMPLATES", ("architectural", "operational", "security_and_compliance", "business")
            ),
            taxonomy_seed_document_types=os.getenv("TAXONOMY_SEED_DOCUMENT_TYPES", "true").strip().lower()
            in {"1", "true", "yes"},
            pdf_text_cleanup=_bool_env("PDF_TEXT_CLEANUP", True),
            child_min_tokens=_int_env("CHILD_MIN_TOKENS", 60),
            contextual_embeddings=_bool_env("CONTEXTUAL_EMBEDDINGS", True),
            answer_context=_choice_env("ANSWER_CONTEXT", "parent", ANSWER_CONTEXT_MODES),
            parent_context_max_tokens=_int_env("PARENT_CONTEXT_MAX_TOKENS", 1000),
            session_ttl_hours=_int_env("SESSION_TTL_HOURS", 12),
            session_idle_minutes=_int_env("SESSION_IDLE_MINUTES", 120),
            session_cookie_secure=_bool_env("SESSION_COOKIE_SECURE", False),
            self_signup=_bool_env("SELF_SIGNUP", True),
            login_max_failures=_int_env("LOGIN_MAX_FAILURES", 5),
            login_lockout_minutes=_int_env("LOGIN_LOCKOUT_MINUTES", 5),
            cors_origins=tuple(o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()),
            bootstrap_admin_email=(os.getenv("BOOTSTRAP_ADMIN_EMAIL") or "").strip().lower() or None,
            bootstrap_admin_password=os.getenv("BOOTSTRAP_ADMIN_PASSWORD") or None,
            chroma_host=(os.getenv("CHROMA_HOST") or "").strip() or None,
            chroma_port=_int_env("CHROMA_PORT", 8001),
            ingestion_mode=_choice_env("INGESTION_MODE", default_ingestion_mode(
                (os.getenv("CHROMA_HOST") or "").strip() or None), INGESTION_MODES),
            ingestion_max_attempts=max(1, _int_env("INGESTION_MAX_ATTEMPTS", 3)),
            ingestion_retry_backoff_seconds=float(os.getenv("INGESTION_RETRY_BACKOFF_SECONDS", "30")),
            worker_lease_seconds=max(30, _int_env("WORKER_LEASE_SECONDS", 120)),
            worker_poll_seconds=float(os.getenv("WORKER_POLL_SECONDS", "2")),
            retrieval_strategy=_choice_env("RETRIEVAL_STRATEGY", "adaptive", RETRIEVAL_STRATEGIES),
            evidence_min_term_coverage=float(os.getenv("EVIDENCE_MIN_TERM_COVERAGE", "0.34")),
            evidence_max_distance=float(os.getenv("EVIDENCE_MAX_DISTANCE", "0.65")),
            eval_datasets_dir=_resolve(os.getenv("EVAL_DATASETS_DIR", "evaluation/datasets")),
        ).validated()

    def validated(self) -> "Settings":
        """Reject chunking parameters that cannot produce sensible chunks."""
        if self.chunking_mode == "parent_child":
            if self.child_chunk_tokens < 8:
                raise ValueError("CHILD_CHUNK_TOKENS must be at least 8")
            if self.parent_chunk_tokens < self.child_chunk_tokens:
                raise ValueError("PARENT_CHUNK_TOKENS must be greater than or equal to CHILD_CHUNK_TOKENS")
            if not 0 <= self.child_chunk_overlap_tokens < self.child_chunk_tokens:
                raise ValueError("CHILD_CHUNK_OVERLAP_TOKENS must be >= 0 and smaller than CHILD_CHUNK_TOKENS")
            if not 0 <= self.parent_chunk_overlap_tokens < self.parent_chunk_tokens:
                raise ValueError("PARENT_CHUNK_OVERLAP_TOKENS must be >= 0 and smaller than PARENT_CHUNK_TOKENS")
        return self


def load_environment() -> None:
    """Load ``.env`` from the project root (does not override real env vars)."""
    env_file = PROJECT_ROOT / ".env"
    if env_file.exists():
        load_dotenv(dotenv_path=env_file, override=False)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    load_environment()
    return Settings.from_env()
