from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.documents import Document

from smartdocs_ai import config
from smartdocs_ai.rag_pipeline import chunk_pages
from smartdocs_ai.uploads import UploadError, sanitize_filename, store_file


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("report.pdf", "report.pdf"),
        ("Report.PDF", "Report.pdf"),
        ("../../etc/passwd.txt", "passwd.txt"),
        ("..\\..\\boot.ini.txt", "boot.ini.txt"),
        ("C:\\Users\\x\\notes.md", "notes.md"),
        ("my file (1).txt", "my file _1_.txt"),
        ("con.txt", "_con.txt"),
        ("na\x00me.txt", "name.txt"),
    ],
)
def test_sanitize_filename(raw, expected):
    assert sanitize_filename(raw) == expected


@pytest.mark.parametrize("raw", ["", None, "..", ".", "/", ".txt", "noext", "../.."])
def test_sanitize_filename_rejects(raw):
    with pytest.raises(UploadError):
        sanitize_filename(raw)


def test_sanitize_filename_truncates_long_names():
    name = sanitize_filename("a" * 500 + ".txt")
    assert len(name) <= 150 and name.endswith(".txt")


def test_store_file_never_overwrites(tmp_path: Path):
    a = store_file(tmp_path, "x.txt", b"1")
    b = store_file(tmp_path, "x.txt", b"2")
    assert (a.name, b.name) == ("x.txt", "x_1.txt")
    assert a.read_bytes() == b"1"


def test_relative_paths_resolve_against_project_root(monkeypatch):
    monkeypatch.setenv("DATA_DIR", "some/data")
    monkeypatch.setenv("CHROMA_PERSIST_DIR", "some/chroma")
    s = config.Settings.from_env()
    assert s.data_dir == (config.PROJECT_ROOT / "some/data").resolve()
    assert s.chroma_persist_dir == (config.PROJECT_ROOT / "some/chroma").resolve()


def test_chunk_pages_ids_are_stable_and_metadata_precise(settings):
    pages = [Document(page_content="hello " * 100, metadata={"source": "/abs/path.pdf", "page": 0})]
    a = chunk_pages(pages, document_version_id="ver1", settings=settings)
    b = chunk_pages(pages, document_version_id="ver1", settings=settings)
    other = chunk_pages(pages, document_version_id="ver2", settings=settings)
    assert len(a.accepted) > 1
    assert [c.id for c in a.accepted] == [c.id for c in b.accepted]  # deterministic
    assert not {c.id for c in a.accepted} & {c.id for c in other.accepted}  # scoped to version
    assert [c.chunk_index for c in a.accepted] == list(range(len(a.accepted)))
    assert all(c.page == 1 for c in a.accepted)  # 1-based


def test_chunk_pages_rejects_blank_chunks(settings):
    pages = [Document(page_content="real text"), Document(page_content="   \n\n  ")]
    result = chunk_pages(pages, document_version_id="v", settings=settings)
    assert [c.text for c in result.accepted] == ["real text"]
    assert result.generated == len(result.accepted) + result.rejected


def test_chunking_strategy_unchanged_from_phase_0_1():
    s = config.Settings.from_env()
    assert (s.chunk_size, s.chunk_overlap) == (1000, 100)


def test_tenant_filter_isolates_vectors(index, embedder):
    for tenant in ("acme", "globex"):
        text = f"{tenant} quarterly revenue report"
        index.upsert([tenant], [embedder.embed_query(text)], [text], [{"tenant_id": tenant}])
    hits = index.query(embedder.embed_query("quarterly revenue"), k=5, tenant_id="acme")
    assert [h.chunk_id for h in hits] == ["acme"]


def test_importing_app_needs_no_credentials():
    """Startup must not construct providers (no API key / Ollama needed to import)."""
    import os
    import subprocess
    import sys

    env = {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}
    env.update(EMBEDDINGS_PROVIDER="openai", LLM_PROVIDER="openai")
    proc = subprocess.run(
        [sys.executable, "-c", "import smartdocs_ai.main as m; print(m.app.title)"],
        cwd=config.PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert "SmartDocs" in proc.stdout


def test_cli_import_files_is_read_only_and_idempotent(tmp_path, settings, session_factory, index, embedder, monkeypatch):
    from smartdocs_ai import cli

    legacy = tmp_path / "legacy_data"
    legacy.mkdir()
    (legacy / "old_notes.txt").write_text("legacy notes about procurement", encoding="utf-8")
    (legacy / "ignore.exe").write_bytes(b"MZ")
    before = {p.name: p.read_bytes() for p in legacy.iterdir()}

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr("smartdocs_ai.vector_store.get_vector_index", lambda: index)
    monkeypatch.setattr("smartdocs_ai.embedding.get_embedding_service", lambda: embedder)

    assert cli.main(["import-files", str(legacy)]) == 0
    assert cli.main(["import-files", str(legacy)]) == 0  # second run: duplicate, nothing re-indexed
    assert {p.name: p.read_bytes() for p in legacy.iterdir()} == before
    assert index.count() == 1
