from __future__ import annotations

import hashlib
import math
import os
import re
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessage

from smartdocs_ai import main
from smartdocs_ai.config import Settings, get_settings
from smartdocs_ai.db import ensure_tenant, make_engine, make_session_factory, migrate
from smartdocs_ai.embedding import EmbeddingService, get_embedding_service
from smartdocs_ai.vector_store import VectorIndex, get_vector_index

TEST_MODEL = "test-keyword-256"


class KeywordEmbeddings(Embeddings):
    """Deterministic bag-of-words hashing embedding.

    Texts that share words get similar vectors, so retrieval in tests is
    meaningful without downloading a model or calling an API.
    """

    dim = 256

    def __init__(self):
        self.calls = 0

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for tok in re.findall(r"[a-z0-9]+", text.lower()):
            vec[int(hashlib.md5(tok.encode()).hexdigest(), 16) % self.dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class PoisonEmbeddings(KeywordEmbeddings):
    """Fails any batch containing the word POISON (permanent failure)."""

    def embed_documents(self, texts):
        self.calls += 1
        if any("POISON" in t for t in texts):
            raise RuntimeError("embedding provider rejected input")
        return [self._embed(t) for t in texts]


class FlakyEmbeddings(KeywordEmbeddings):
    """Fails the first ``failures`` calls, then succeeds (transient failure)."""

    def __init__(self, failures: int):
        super().__init__()
        self.failures = failures

    def embed_documents(self, texts):
        self.calls += 1
        if self.calls <= self.failures:
            raise TimeoutError("embedding provider timed out")
        return [self._embed(t) for t in texts]


class RecordingLLM:
    """Stand-in chat model that records prompts and returns a canned answer."""

    def __init__(self, answer: str = "Fake answer [1]", error: Exception | None = None):
        self.answer = answer
        self.error = error
        self.calls: list[list] = []

    def invoke(self, messages):
        self.calls.append(messages)
        if self.error:
            raise self.error
        return AIMessage(content=self.answer)

    @property
    def last_prompt(self) -> str:
        return "\n".join(m.content for m in self.calls[-1])


def make_embedder(embeddings: Embeddings, batch_size: int = 64, max_retries: int = 1) -> EmbeddingService:
    return EmbeddingService(
        embeddings, provider="test", model_name=TEST_MODEL,
        batch_size=batch_size, max_retries=max_retries, backoff_seconds=0,
    )


@pytest.fixture
def database_url(tmp_path: Path):
    """A fresh, empty database per test: SQLite by default. With SMARTDOCS_TEST_POSTGRES_URL set
    (e.g. postgresql+psycopg://user@localhost:5432/postgres) every test gets its own PostgreSQL
    database, created here and dropped afterwards, so the whole suite runs against PostgreSQL."""
    admin = os.getenv("SMARTDOCS_TEST_POSTGRES_URL")
    if not admin:
        yield f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
        return
    from sqlalchemy import create_engine, text

    name = f"sd_test_{uuid.uuid4().hex[:12]}"
    engine = create_engine(admin, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    yield f"{admin.rsplit('/', 1)[0]}/{name}"
    with engine.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    engine.dispose()


@pytest.fixture
def settings(tmp_path: Path, database_url: str) -> Settings:
    base = Settings.from_env()
    return replace(
        base,
        data_dir=tmp_path / "data",
        database_url=database_url,
        auto_migrate=True,
        chroma_persist_dir=tmp_path / "chroma",
        index_version="v2",
        chroma_collection="test_chunks_v2",
        tenant_id="default",
        embeddings_provider="test",
        max_upload_bytes=64 * 1024,
        max_files_per_request=3,
        max_top_k=8,
        chunk_size=200,
        chunk_overlap=20,
        # Small parent-child sizes so short test documents still produce several parents and children.
        chunking_mode="parent_child",
        parent_chunk_tokens=60,
        parent_chunk_overlap_tokens=0,
        child_chunk_tokens=24,
        child_chunk_overlap_tokens=4,
        taxonomy_seed_templates=("architectural", "operational", "security_and_compliance", "business"),
        taxonomy_seed_document_types=True,
        # Legacy suites assert passage-level behaviour; enrichment is covered by dedicated tests.
        child_min_tokens=0,
        answer_context="child",
        session_ttl_hours=12,
        session_idle_minutes=120,
        login_max_failures=5,
        login_lockout_minutes=5,
        bootstrap_admin_email=None,
        bootstrap_admin_password=None,
        embed_batch_size=64,
        embed_max_retries=1,
        embed_retry_backoff_seconds=0,
        # The request runs the worker code itself, so API tests see finished jobs. Worker behaviour
        # (queueing, claiming, leases, automatic retries) is covered by tests/test_worker.py.
        ingestion_mode="inline",
        ingestion_max_attempts=1,
        ingestion_retry_backoff_seconds=0,
        # The keyword test embedder's distances are not on a real model's scale, so the distance leg of
        # the evidence check is off for legacy suites; tests/test_orchestration.py covers it.
        evidence_max_distance=2.0,
    )


@pytest.fixture
def session_factory(settings):
    migrate.upgrade(settings.database_url)
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    with factory() as s:
        ensure_tenant(s, settings.tenant_id)
    yield factory
    engine.dispose()


@pytest.fixture
def session(session_factory):
    with session_factory() as s:
        yield s


@pytest.fixture
def index(settings) -> VectorIndex:
    return VectorIndex(
        persist_directory=str(settings.chroma_persist_dir),
        collection_name=settings.chroma_collection,
        index_version=settings.index_version,
        embedding_model=TEST_MODEL,
    )


@pytest.fixture
def embedder() -> EmbeddingService:
    return make_embedder(KeywordEmbeddings())


@pytest.fixture
def llm() -> RecordingLLM:
    return RecordingLLM()


class Overrides:
    """Lets a test swap the embedder/LLM mid-test (e.g. to simulate recovery)."""

    def __init__(self, embedder, llm):
        self.embedder = embedder
        self.llm = llm


@pytest.fixture
def overrides(embedder, llm) -> Overrides:
    return Overrides(embedder, llm)


ADMIN_EMAIL = "tester@example.com"
PASSWORD = "correct horse battery staple"
CSRF = {"X-SmartDocs-Client": "test"}


def make_member(session_factory, email: str, role: str = "member", tenant: str = "default", *,
                all_domains: bool = False, password: str = PASSWORD):
    """Create an account + membership directly (bypassing the API). Returns the membership."""
    from smartdocs_ai.auth import create_user_with_membership

    with session_factory() as s:
        ensure_tenant(s, tenant)
        m = create_user_with_membership(s, tenant_id=tenant, email=email, password=password, role=role)
        if all_domains and not m.all_domains:
            m.all_domains = True
            s.commit()
        return m


def signed_in(email: str, password: str = PASSWORD) -> TestClient:
    """A started TestClient signed in as ``email`` (caller must close it)."""
    c = TestClient(main.app, headers=CSRF)
    c.__enter__()
    r = c.post("/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return c


@pytest.fixture
def app_overrides(settings, session_factory, index, overrides):
    from smartdocs_ai.auth import THROTTLE

    THROTTLE._failures.clear()
    main.app.dependency_overrides = {
        get_settings: lambda: settings,
        main.get_session_factory: lambda: session_factory,
        get_vector_index: lambda: index,
        get_embedding_service: lambda: overrides.embedder,
        main.get_llm: lambda: overrides.llm,
    }
    yield
    main.app.dependency_overrides = {}


@pytest.fixture
def anon(app_overrides):
    """A client with no session."""
    with TestClient(main.app, headers=CSRF) as c:
        yield c


@pytest.fixture
def client(app_overrides, session_factory):
    """Signed in as a tenant admin of the default tenant."""
    make_member(session_factory, ADMIN_EMAIL, "tenant_admin")
    c = signed_in(ADMIN_EMAIL)
    yield c
    c.__exit__(None, None, None)


@pytest.fixture
def login_as(app_overrides, session_factory):
    """``login_as(email, role="member", tenant="default", all_domains=False)`` -> signed-in client."""
    clients: list[TestClient] = []

    def factory(email: str, role: str = "member", tenant: str = "default", all_domains: bool = False):
        make_member(session_factory, email, role, tenant, all_domains=all_domains)
        c = signed_in(email)
        clients.append(c)
        return c

    yield factory
    for c in clients:
        c.__exit__(None, None, None)


def upload(client, *files):
    return client.post("/add_docs", files=[("files", f) for f in files])


def make_pdf(pages: list[str]) -> bytes:
    """Build a minimal valid PDF with one line of text per page."""
    objects: list[bytes] = []
    n_pages = len(pages)
    page_ids = [3 + 2 * i for i in range(n_pages)]
    font_id = 3 + 2 * n_pages
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    for i, text in enumerate(pages):
        content_id = page_ids[i] + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {content_id} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{num} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)
