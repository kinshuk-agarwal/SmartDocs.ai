"""Retrieval evaluation datasets: format, loading and validation.

A dataset is a directory under ``EVAL_DATASETS_DIR`` (default ``evaluation/datasets``)::

    <name>/dataset.json      queries, graded relevance judgments, verification status
    <name>/corpus/...        optional: the documents the judgments refer to

Judgments do not name chunk IDs (those change with every new version, re-chunking or a fresh
database). Each one names a document and a short *verbatim quote* from it; a retrieved chunk is
relevant at the judgment's grade when it belongs to that document and contains the quote
(compared after Unicode/whitespace/case normalisation). A reviewer verifies a judgment by finding
the quote in the source document.

Two modes:

- **corpus** (the dataset lists ``corpus`` files): the files are loaded into a dedicated evaluation
  tenant and retrieval is restricted to them, so results never depend on what users uploaded.
  ``document`` in a judgment is a corpus ``key``.
- **live** (no ``corpus``): the dataset is evaluated against the caller's own workspace, with the
  caller's document access; ``document`` in a judgment is a document filename there.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from .uploads import SUPPORTED_EXTS

DATASET_FILE = "dataset.json"
CATEGORIES = ("factual", "identifier", "multi_section", "multi_document", "unanswerable")
Category = Literal["factual", "identifier", "multi_section", "multi_document", "unanswerable"]
SLUG = r"^[a-z0-9][a-z0-9_.-]{0,63}$"
_WS = re.compile(r"\s+")


class DatasetError(Exception):
    """The dataset cannot be loaded or is invalid; the message says why."""


def normalize_text(text: str) -> str:
    """The form quotes and chunk texts are compared in: NFKC, case-folded, whitespace collapsed."""
    return _WS.sub(" ", unicodedata.normalize("NFKC", text)).casefold().strip()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CorpusDocument(_Strict):
    key: str = Field(pattern=SLUG)
    path: str = Field(description="Relative to the dataset directory, e.g. corpus/runbook.md")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("path")
    @classmethod
    def _safe_path(cls, value: str) -> str:
        p = Path(value)
        if p.is_absolute() or ".." in p.parts or p.suffix.lower() not in SUPPORTED_EXTS:
            raise ValueError(f"corpus path must be relative, stay inside the dataset and be one of "
                             f"{', '.join(sorted(SUPPORTED_EXTS))}")
        return value


class Judgment(_Strict):
    document: str = Field(min_length=1, description="Corpus key (corpus mode) or filename (live mode)")
    quote: str = Field(min_length=8, max_length=500, description="Verbatim span of the relevant passage")
    grade: int = Field(ge=1, le=3, description="3 directly answers, 2 relevant, 1 partially relevant")
    note: str | None = None


class Verification(_Strict):
    status: Literal["pending", "verified"]
    by: str | None = None
    on: date | None = None
    method: str | None = None

    @model_validator(mode="after")
    def _complete(self) -> "Verification":
        if self.status == "verified" and not (self.by and self.on):
            raise ValueError("a verified query needs 'by' and 'on'")
        return self


class EvalQuery(_Strict):
    id: str = Field(pattern=SLUG)
    category: Category
    query: str = Field(min_length=3, max_length=2000)
    relevant: list[Judgment] = Field(default_factory=list)
    notes: str | None = None
    verification: Verification

    @model_validator(mode="after")
    def _consistent(self) -> "EvalQuery":
        if self.category == "unanswerable" and self.relevant:
            raise ValueError(f"{self.id}: an unanswerable query has no relevant passages")
        if self.category != "unanswerable" and not self.relevant:
            raise ValueError(f"{self.id}: needs at least one relevant passage (or category 'unanswerable')")
        quotes = [(j.document, normalize_text(j.quote)) for j in self.relevant]
        if len(set(quotes)) != len(quotes):
            raise ValueError(f"{self.id}: duplicate judgment")
        if self.category == "multi_document" and len({j.document for j in self.relevant}) < 2:
            raise ValueError(f"{self.id}: a multi_document query needs passages from at least two documents")
        return self

    def judgment_key(self, index: int) -> str:
        return f"{self.id}#{index}"


class DatasetSpec(_Strict):
    format: Literal[1] = 1
    name: str = Field(pattern=SLUG)
    version: str = Field(min_length=1, max_length=32)
    purpose: Literal["smoke_test", "benchmark"]
    description: str | None = None
    corpus: list[CorpusDocument] | None = None
    queries: list[EvalQuery] = Field(min_length=1)

    @model_validator(mode="after")
    def _references(self) -> "DatasetSpec":
        ids = [q.id for q in self.queries]
        if len(set(ids)) != len(ids):
            raise ValueError("query ids must be unique")
        if self.corpus is not None:
            keys = [d.key for d in self.corpus]
            if not keys or len(set(keys)) != len(keys):
                raise ValueError("corpus keys must be unique and the corpus non-empty")
            names = [Path(d.path).name for d in self.corpus]
            if len(set(names)) != len(names):
                raise ValueError("corpus file names must be unique (they become document filenames)")
            for q in self.queries:
                for j in q.relevant:
                    if j.document not in keys:
                        raise ValueError(f"{q.id}: unknown corpus document {j.document!r}")
        return self


@dataclass(frozen=True)
class LoadedDataset:
    spec: DatasetSpec
    directory: Path
    sha256: str  # of dataset.json: identifies exactly which labels a run used

    @property
    def mode(self) -> Literal["corpus", "live"]:
        return "corpus" if self.spec.corpus is not None else "live"

    @property
    def unverified_count(self) -> int:
        return sum(q.verification.status != "verified" for q in self.spec.queries)

    @property
    def labels_verified(self) -> bool:
        return self.unverified_count == 0

    def corpus_files(self) -> list[tuple[CorpusDocument, str, bytes]]:
        """(entry, filename, content) per corpus document, with the content checked against its
        recorded sha256: labels were verified against exactly that file."""
        out = []
        for doc in self.spec.corpus or []:
            path = (self.directory / doc.path).resolve()
            if not path.is_relative_to(self.directory.resolve()) or not path.is_file():
                raise DatasetError(f"Corpus file {doc.path} is missing")
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != doc.sha256:
                raise DatasetError(f"Corpus file {doc.path} does not match its sha256: the file changed, so its "
                                   f"relevance labels must be re-verified and the hash updated")
            out.append((doc, path.name, content))
        return out


def load_dataset(directory: Path) -> LoadedDataset:
    path = directory / DATASET_FILE
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise DatasetError(f"{path.name} not found in {directory.name}") from exc
    try:
        spec = DatasetSpec.model_validate(json.loads(raw))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DatasetError(f"{directory.name}/{DATASET_FILE} is not valid JSON: {exc}") from exc
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'dataset'}: {e['msg']}" for e in exc.errors())
        raise DatasetError(f"{directory.name}/{DATASET_FILE} is invalid: {problems}") from exc
    if spec.name != directory.name:
        raise DatasetError(f"Dataset name {spec.name!r} must match its directory {directory.name!r}")
    loaded = LoadedDataset(spec=spec, directory=directory, sha256=hashlib.sha256(raw).hexdigest())
    loaded.corpus_files()  # fail now, not mid-run, if a corpus file is missing or changed
    return loaded


def dataset_directory(root: Path, name: str) -> Path:
    """The directory of dataset ``name``; names are slugs, so this never leaves ``root``."""
    if not re.fullmatch(SLUG, name):
        raise DatasetError(f"Invalid dataset name {name!r}")
    return root / name


def discover_datasets(root: Path) -> list[tuple[str, LoadedDataset | None, str | None]]:
    """Every dataset directory under ``root``: (name, dataset or None, error or None)."""
    if not root.is_dir():
        return []
    found = []
    for directory in sorted(p for p in root.iterdir() if (p / DATASET_FILE).is_file()):
        try:
            found.append((directory.name, load_dataset(directory), None))
        except DatasetError as exc:
            found.append((directory.name, None, str(exc)))
    return found
