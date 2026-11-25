"""Start the real SmartDocs FastAPI app for end-to-end tests.

    python frontend/e2e/backend.py --storage <dir> --port 8765 [--fake-llm]

Everything is real (SQLite + Alembic migrations, Chroma, the configured embedding model, the
ingestion pipeline and retrieval) except, with ``--fake-llm``, answer generation: a deterministic
*test-only* stand-in quotes the first sentence of the top retrieved excerpts with ``[n]``
citations, so the Ask workflow can be verified without a running LLM server. Without the flag the
configured provider (e.g. Ollama) is used.

Storage is isolated in ``--storage`` and wiped on start; user data is never touched.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ExtractiveTestLLM:
    """Test double for the chat model. Never used outside e2e runs."""

    def invoke(self, messages):
        from langchain_core.messages import AIMessage

        prompt = messages[-1].content
        excerpts = re.findall(r"\[(\d+)\] \(source: [^)]*\)\n(.*?)(?=\n\n\[\d+\] \(source:|\n\nQuestion:)", prompt, re.S)
        parts = []
        for n, text in excerpts[:2]:
            prose = " ".join(line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#"))
            sentence = re.split(r"(?<=[.!?])\s", prose, maxsplit=1)[0].strip()
            parts.append(f"- {sentence} [{n}]")
        body = "\n".join(parts) or "I don't know."
        return AIMessage(content=f"**Test answer (extractive stand-in, not an LLM):**\n\n{body}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--storage", required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--fake-llm", action="store_true")
    args = parser.parse_args()

    storage = Path(args.storage).resolve()
    if storage.exists():
        shutil.rmtree(storage)
    storage.mkdir(parents=True)
    os.environ.update(
        DATA_DIR=str(storage / "data"),
        DATABASE_URL=f"sqlite:///{(storage / 'smartdocs.db').as_posix()}",
        CHROMA_PERSIST_DIR=str(storage / "chroma"),
        AUTO_MIGRATE="true",
        # The first tenant admin of the fresh e2e database (see workflows.spec.ts).
        BOOTSTRAP_ADMIN_EMAIL="admin@e2e.test",
        BOOTSTRAP_ADMIN_PASSWORD="e2e admin password",
        # Keep the legacy passage-level expectations of the existing workflows.
        ANSWER_CONTEXT="child",
    )
    sys.path.insert(0, str(ROOT))

    import uvicorn

    from smartdocs_ai import main as app_module

    if args.fake_llm:
        app_module.app.dependency_overrides[app_module.get_llm] = lambda: ExtractiveTestLLM()
    uvicorn.run(app_module.app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
