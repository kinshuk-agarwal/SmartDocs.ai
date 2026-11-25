"""Document chunking: parent-child (default) and flat.

Parent-child model (``CHUNKING_MODE=parent_child``):

    document version  = the notebook
    parent chunk      = a chapter / section (~PARENT_CHUNK_TOKENS), stored in SQL, not embedded
    child chunk       = a paragraph / passage (~CHILD_CHUNK_TOKENS, CHILD_CHUNK_OVERLAP_TOKENS
                        overlap), stored in SQL, embedded and indexed in Chroma

All segments of a version (PDF pages, CSV rows, a text file) are joined into one text so a
parent can span pages. Offsets (``start_index`` / ``end_index``) are character offsets in that
joined text; ``page`` / ``row`` are mapped back from the offsets. Children never cross their
parent's boundary, nor a page or row boundary, so a child's page/row citation is always exact.
Markdown headings are preferred split points and become ``section_title``.

IDs are deterministic (uuid5 of version, strategy, position and text hash), so re-chunking the
same version with the same parameters yields the same IDs and re-indexing never duplicates.

Sizes are approximate tokens (:func:`estimate_tokens`: words and punctuation marks), which is
model-agnostic; they are configuration, not fixed limits.

Flat model (``CHUNKING_MODE=flat``): the Phase 0.1 character splitter, unchanged.
"""
from __future__ import annotations

import bisect
import hashlib
import re
import uuid
from dataclasses import dataclass, field
from typing import Sequence

from langchain_core.documents import Document as LCDocument
from langchain_text_splitters import Language, RecursiveCharacterTextSplitter

from .config import Settings
from .db.models import ChunkLevel

# Namespace for deterministic chunk IDs. Never change it: doing so changes every chunk ID.
CHUNK_ID_NAMESPACE = uuid.UUID("6f1c0a52-3b7e-4d0b-9a55-2f0e4c7d8a11")

SEGMENT_SEPARATOR = "\n\n"
TOKENIZER_ID = "approx_v1"
CLEANUP_ID = "v1"  # PDF text cleanup rules; bump when they change (changes chunk IDs)
CONTEXT_ID = "v1"  # contextual embedding header format; bump when it changes (re-embeds)
_TOKEN_RE = re.compile(r"\w+|[^\w\s]", re.UNICODE)
_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t#]*$", re.MULTILINE)
MAX_SECTION_TITLE = 200


def estimate_tokens(text: str) -> int:
    """Approximate token count: words plus punctuation marks. Deterministic and model-agnostic."""
    return len(_TOKEN_RE.findall(text))


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def chunking_strategy(settings: Settings) -> str:
    """Identifies the chunking parameters; part of every chunk ID."""
    if settings.chunking_mode == "flat":
        return f"recursive_character:size={settings.chunk_size}:overlap={settings.chunk_overlap}"
    return (
        f"parent_child:parent={settings.parent_chunk_tokens}:parent_overlap={settings.parent_chunk_overlap_tokens}"
        f":child={settings.child_chunk_tokens}:child_overlap={settings.child_chunk_overlap_tokens}"
        f":tokens={TOKENIZER_ID}"
        + (f":min={settings.child_min_tokens}" if settings.child_min_tokens else "")
        + (f":clean={CLEANUP_ID}" if settings.pdf_text_cleanup else "")
        + (f":ctx={CONTEXT_ID}" if settings.contextual_embeddings else "")
    )


def stable_chunk_id(document_version_id: str, strategy: str, chunk_index: int, chunk_text_hash: str) -> str:
    """Same version + same chunking + same text => same ID, across re-indexing runs."""
    key = f"{document_version_id}|{strategy}|{chunk_index}|{chunk_text_hash}"
    return uuid.uuid5(CHUNK_ID_NAMESPACE, key).hex


def stable_parent_id(document_version_id: str, strategy: str, parent_index: int, parent_text_hash: str) -> str:
    key = f"{document_version_id}|{strategy}|parent|{parent_index}|{parent_text_hash}"
    return uuid.uuid5(CHUNK_ID_NAMESPACE, key).hex


@dataclass
class ChunkSpec:
    """A chunk that is embedded and indexed (a child, or a flat chunk)."""

    id: str
    chunk_index: int
    text: str
    text_hash: str
    start_index: int | None
    page: int | None
    row: int | None
    level: str | None = None  # "child", or None for a flat chunk
    parent_id: str | None = None
    position_in_parent: int | None = None
    end_index: int | None = None
    page_end: int | None = None
    token_count: int | None = None
    section_title: str | None = None
    embed_text: str | None = None  # text sent to the embedding model (context header + text); None = text


@dataclass
class ParentSpec:
    id: str
    parent_index: int
    text: str
    text_hash: str
    token_count: int
    start_index: int
    end_index: int
    page_start: int | None
    page_end: int | None
    row_start: int | None
    row_end: int | None
    section_title: str | None
    child_count: int = 0


@dataclass
class ChunkingResult:
    accepted: list[ChunkSpec] = field(default_factory=list)  # embedded chunks (children or flat)
    rejected: int = 0
    parents: list[ParentSpec] = field(default_factory=list)
    title: str | None = None

    @property
    def generated(self) -> int:
        return len(self.accepted) + self.rejected


# --------------------------------------------------------------------------- flat (Phase 0.1)


def chunk_pages(pages: list[LCDocument], *, document_version_id: str, settings: Settings) -> ChunkingResult:
    """Flat character chunks, split per page/row with the Phase 0.1 strategy; rejects blank chunks."""
    strategy = f"recursive_character:size={settings.chunk_size}:overlap={settings.chunk_overlap}"
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap, add_start_index=True
    )
    result = ChunkingResult()
    for piece in splitter.split_documents(pages):
        if not piece.page_content.strip():
            result.rejected += 1
            continue
        meta = piece.metadata
        index = len(result.accepted)
        h = text_hash(piece.page_content)
        result.accepted.append(
            ChunkSpec(
                id=stable_chunk_id(document_version_id, strategy, index, h),
                chunk_index=index,
                text=piece.page_content,
                text_hash=h,
                start_index=meta.get("start_index") if isinstance(meta.get("start_index"), int) else None,
                page=meta["page"] + 1 if isinstance(meta.get("page"), int) else None,  # PyPDF is 0-based
                row=meta["row"] + 1 if isinstance(meta.get("row"), int) else None,  # CSVLoader is 0-based
            )
        )
    return result




# --------------------------------------------------------------------------- text cleanup (PDF)

_PAGE_NUMBER_RE = re.compile(r"^\s*(?:page\s+)?(?:\d{1,4}|[ivxlcdm]{1,6})(?:\s+of\s+\d{1,4})?\s*$", re.I)
_DOT_LEADER_RE = re.compile(r"(?:\s*\.){4,}\s*")
_HYPHEN_BREAK_RE = re.compile(r"([a-z])-\n([a-z])")
SOFT_WRAP_MIN_LINE = 40  # only lines at least this long are treated as wrapped prose
_REPLACEMENT_APOSTROPHE_RE = re.compile(r"(?<=\w)�(?=(?:s|t|d|m|ll|re|ve)\b)")
EDGE_LINES = 3


def _line_key(line: str) -> str:
    return re.sub(r"\d+", "#", " ".join(line.split()).lower())


def _join_soft_wraps(text: str) -> str:
    """Join a line to the next when it reads as wrapped prose: a long line ending mid-sentence
    followed by a line starting in lower case. Short lines (headings, list items) are kept."""
    out: list[str] = []
    for line in text.split("\n"):
        prev = out[-1] if out else ""
        if prev and len(prev) >= SOFT_WRAP_MIN_LINE and re.search(r"[a-z0-9,;()]\s*$", prev) and line[:1].islower():
            out[-1] = prev.rstrip() + " " + line.lstrip()
        else:
            out.append(line)
    return "\n".join(out)


@dataclass
class CleanedPages:
    pages: list[LCDocument]
    running_titles: list[str | None]  # per page: a chapter running head removed from that page
    removed_lines: int = 0


def clean_pdf_pages(pages: list[LCDocument]) -> CleanedPages:
    """Remove page furniture from extracted PDF text and repair common extraction artefacts.

    - Lines repeated near the top/bottom of many pages (running headers/footers) and bare page
      numbers are removed. Running heads that change between chapters (present on some pages but
      not almost all) are remembered per page and used as section context.
    - Table-of-contents dot leaders are collapsed, words hyphenated across a line break are joined,
      soft line wraps inside a sentence become spaces, whitespace-only lines are emptied.
    - U+FFFD between a word and an English contraction suffix is read as an apostrophe.
    """
    texts = [p.page_content or "" for p in pages]
    n = len(texts)
    edge_keys: list[set[str]] = []
    for text in texts:
        lines = [ln for ln in text.split("\n") if ln.strip()]
        edge_keys.append({_line_key(ln) for ln in lines[:EDGE_LINES] + lines[-EDGE_LINES:]})
    counts: dict[str, int] = {}
    for keys in edge_keys:
        for k in keys:
            counts[k] = counts.get(k, 0) + 1
    threshold = max(3, int(0.3 * n))
    boilerplate = {k for k, c in counts.items() if n >= 3 and c >= threshold and re.search(r"[a-z]", k)}
    near_all = {k for k in boilerplate if counts[k] >= 0.8 * n}

    out_pages: list[LCDocument] = []
    running: list[str | None] = []
    removed = 0
    for page, text in zip(pages, texts):
        lines = [ln.rstrip() for ln in text.split("\n")]
        nonempty = [i for i, ln in enumerate(lines) if ln.strip()]
        edges = set(nonempty[:EDGE_LINES] + nonempty[-EDGE_LINES:])
        title = None
        kept: list[str] = []
        for i, ln in enumerate(lines):
            if i in edges:
                key = _line_key(ln)
                if key in boilerplate:
                    if key not in near_all and title is None and len(ln.strip()) >= 4:
                        title = " ".join(ln.split())
                    removed += 1
                    continue
                if _PAGE_NUMBER_RE.match(ln):
                    removed += 1
                    continue
            kept.append(ln if ln.strip() else "")
        body = "\n".join(kept)
        body = _DOT_LEADER_RE.sub(" … ", body)
        body = _HYPHEN_BREAK_RE.sub(r"\1\2", body)
        body = _join_soft_wraps(body)
        body = _REPLACEMENT_APOSTROPHE_RE.sub("’", body)
        body = re.sub(r"[ \t]{2,}", " ", body)
        body = re.sub(r"\n{3,}", "\n\n", body).strip()
        out_pages.append(LCDocument(page_content=body, metadata=dict(page.metadata or {})))
        running.append(title)
    return CleanedPages(out_pages, running, removed)


# --------------------------------------------------------------------------- headings and titles

_NUMBERED_HEADING_RE = re.compile(r"^(?:\d+(?:\.\d+)*\.?|[A-Z]\.|Chapter\s+\d+|Section\s+\d+|Appendix\s+[A-Z0-9]+)\s+\S")
_CAPTION_RE = re.compile(r"^(?:figure|fig\.|table|chart|source|note)\b", re.I)
_SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "of", "on", "or", "the", "to", "vs", "with"}


def looks_like_heading(line: str) -> bool:
    """Deterministic heading heuristic for plain/PDF text: a short stand-alone line in title case
    (or numbered), not a sentence, caption, page furniture or table-of-contents entry."""
    text = " ".join(line.split())
    if not 4 <= len(text) <= 90 or "…" in text or _CAPTION_RE.match(text) or _PAGE_NUMBER_RE.match(text):
        return False
    if text[-1] in ".,;:!?" or not (text[0].isupper() or text[0].isdigit()):
        return False
    words = text.split()
    if not 1 <= len(words) <= 12:
        return False
    if _NUMBERED_HEADING_RE.match(text):
        return sum(c.isalpha() for c in text) >= 3
    significant = [w for w in words if any(c.isalpha() for c in w) and w.lower() not in _SMALL_WORDS]
    if not significant:
        return False
    capitalised = sum(w[0].isupper() for w in significant)
    return capitalised / len(significant) >= 0.75


def document_title(pages: list[LCDocument], filename: str) -> str:
    """PDF metadata title, else the first Markdown heading, else the filename made readable."""
    for p in pages[:1]:
        raw = str((p.metadata or {}).get("title") or "").strip()
        raw = re.sub(r"^Microsoft (?:Word|PowerPoint) - ", "", raw)
        if 3 <= len(raw) <= 200 and not re.fullmatch(r"[\w .-]+\.(?:docx?|pptx?|pdf|txt)", raw, re.I):
            return raw
    for p in pages[:3]:
        m = _HEADING_RE.search(p.page_content or "")
        if m:
            return m.group(2).strip()[:200]
    for line in (pages[0].page_content if pages else "").split("\n")[:15]:
        text = " ".join(line.split())
        if len(text.split()) >= 2 and looks_like_heading(text):
            return text[:200]
    stem = re.sub(r"\.[A-Za-z0-9]+$", "", filename or "")
    stem = re.sub(r"[_\-]+", " ", stem).strip()
    return " ".join(stem.split())[:200] or (filename or "Document")


def contextual_text(title: str | None, section: str | None, text: str) -> str:
    """The text that is embedded for a passage: document and section context, then the passage."""
    header = " — ".join(x for x in (title, section) if x)
    return f"{header}\n\n{text}" if header else text


# --------------------------------------------------------------------------- parent-child


@dataclass
class _Segment:
    start: int
    end: int
    page: int | None
    row: int | None
    running_title: str | None = None


class _JoinedText:
    """All segments of a version joined into one text, with offset -> page/row/section lookup."""

    def __init__(self, pages: Sequence[LCDocument], running_titles: Sequence[str | None] | None = None,
                 markdown: bool = False):
        parts: list[str] = []
        self.segments: list[_Segment] = []
        offset = 0
        for i, doc in enumerate(pages):
            if i:
                parts.append(SEGMENT_SEPARATOR)
                offset += len(SEGMENT_SEPARATOR)
            meta = doc.metadata or {}
            self.segments.append(_Segment(
                start=offset, end=offset + len(doc.page_content),
                page=meta["page"] + 1 if isinstance(meta.get("page"), int) else None,
                row=meta["row"] + 1 if isinstance(meta.get("row"), int) else None,
                running_title=running_titles[i] if running_titles and i < len(running_titles) else None,
            ))
            parts.append(doc.page_content)
            offset += len(doc.page_content)
        self.text = "".join(parts)
        self._starts = [s.start for s in self.segments]
        headings = [(m.start(), m.group(2).strip()) for m in _HEADING_RE.finditer(self.text)]
        if not markdown and not headings and all(s.row is None for s in self.segments):
            headings = self._plain_headings()
        self._headings = headings
        self._heading_starts = [h[0] for h in self._headings]

    def _plain_headings(self) -> list[tuple[int, str]]:
        """Stand-alone heading-like lines (preceded by a blank line or a segment start)."""
        found: list[tuple[int, str]] = []
        seg_starts = set(self._starts)
        pos = 0
        previous_blank = True
        for line in self.text.split("\n"):
            stripped = line.strip()
            if stripped and (previous_blank or pos in seg_starts) and looks_like_heading(stripped):
                found.append((pos, " ".join(stripped.split())))
            previous_blank = not stripped
            pos += len(line) + 1
        return found

    def spans_within(self, start: int, end: int) -> list[tuple[int, int]]:
        """[start, end) cut at segment (page / row) boundaries; separators between segments dropped."""
        out = []
        for seg in self.segments:
            s, e = max(start, seg.start), min(end, seg.end)
            if s < e:
                out.append((s, e))
        return out or [(start, end)]

    def segment_at(self, offset: int) -> _Segment | None:
        if not self.segments:
            return None
        return self.segments[max(0, bisect.bisect_right(self._starts, offset) - 1)]

    def section_title(self, start: int, end: int) -> str | None:
        """A heading at or before the span's start, else the first heading inside it, else the
        page's running head (PDF chapter title)."""
        if self._headings:
            i = bisect.bisect_right(self._heading_starts, start) - 1
            if i >= 0:
                return self._headings[i][1][:MAX_SECTION_TITLE]
            first = self._headings[0]
            if first[0] < end:
                return first[1][:MAX_SECTION_TITLE]
        seg = self.segment_at(start)
        return seg.running_title[:MAX_SECTION_TITLE] if seg and seg.running_title else None


def _locate(text: str, pieces: list[str], base: int = 0) -> list[tuple[str, int]]:
    """Character offset of each split piece, in order. LangChain's own start_index assumes a
    character-based overlap, which is wrong for token-sized chunks, so offsets are found here:
    each piece is searched for after the previous piece's start."""
    out: list[tuple[str, int]] = []
    cursor = 0
    for piece in pieces:
        pos = text.find(piece, cursor)
        if pos < 0:  # defensive: splitters only return substrings
            pos = text.find(piece)
        pos = max(pos, 0)
        out.append((piece, base + pos))
        cursor = pos + 1
    return out


def _merge_small(full_text: str, pieces: list[tuple[str, int]], min_tokens: int, max_tokens: int) -> list[tuple[str, int]]:
    """Merge passages smaller than ``min_tokens`` into a neighbour (previous, else next) when the
    result stays within ``max_tokens``. Merged text is the exact source span, so offsets stay exact."""
    if min_tokens <= 0 or len(pieces) < 2:
        return pieces
    spans = [[start, start + len(text)] for text, start in pieces]
    i = 0
    while i < len(spans) and len(spans) > 1:
        s, e = spans[i]
        if estimate_tokens(full_text[s:e]) >= min_tokens:
            i += 1
            continue
        if i > 0 and estimate_tokens(full_text[spans[i - 1][0]:e]) <= max_tokens:
            spans[i - 1][1] = max(spans[i - 1][1], e)
            del spans[i]
            continue
        if i + 1 < len(spans) and estimate_tokens(full_text[s:spans[i + 1][1]]) <= max_tokens:
            spans[i + 1][0] = s
            del spans[i]
            continue
        i += 1
    return [(full_text[s:e], s) for s, e in spans]


def _splitter(chunk_tokens: int, overlap_tokens: int, markdown: bool) -> RecursiveCharacterTextSplitter:
    if markdown:
        return RecursiveCharacterTextSplitter(
            separators=RecursiveCharacterTextSplitter.get_separators_for_language(Language.MARKDOWN),
            is_separator_regex=True, chunk_size=chunk_tokens, chunk_overlap=overlap_tokens,
            length_function=estimate_tokens,
        )
    return RecursiveCharacterTextSplitter(
        chunk_size=chunk_tokens, chunk_overlap=overlap_tokens, length_function=estimate_tokens,
    )


def chunk_parent_child(
    pages: list[LCDocument], *, document_version_id: str, settings: Settings, file_type: str | None = None,
    title: str | None = None,
) -> ChunkingResult:
    strategy = chunking_strategy(settings)
    kind = (file_type or "").lower().lstrip(".")
    markdown = kind == "md"
    running = None
    if kind == "pdf" and settings.pdf_text_cleanup:
        cleaned = clean_pdf_pages(pages)
        pages, running = cleaned.pages, cleaned.running_titles
    joined = _JoinedText(pages, running, markdown=markdown)
    parent_splitter = _splitter(settings.parent_chunk_tokens, settings.parent_chunk_overlap_tokens, markdown)
    child_splitter = _splitter(settings.child_chunk_tokens, settings.child_chunk_overlap_tokens, markdown)
    max_merged = int(settings.child_chunk_tokens * 1.5)

    result = ChunkingResult(title=title)
    for parent_text, p_start in _locate(joined.text, parent_splitter.split_text(joined.text)):
        if not parent_text.strip():
            result.rejected += 1
            continue
        p_end = p_start + len(parent_text)
        first, last = joined.segment_at(p_start), joined.segment_at(max(p_start, p_end - 1))
        p_hash = text_hash(parent_text)
        parent = ParentSpec(
            id=stable_parent_id(document_version_id, strategy, len(result.parents), p_hash),
            parent_index=len(result.parents), text=parent_text, text_hash=p_hash,
            token_count=estimate_tokens(parent_text), start_index=p_start, end_index=p_end,
            page_start=first.page if first else None, page_end=last.page if last else None,
            row_start=first.row if first else None, row_end=last.row if last else None,
            section_title=joined.section_title(p_start, p_end),
        )
        # Children stay within one page (PDF) or row (CSV) so page/row citations are exact, except
        # that a passage too small to be useful on its own is merged into a neighbour.
        pieces = [
            located
            for s, e in joined.spans_within(p_start, p_end)
            for located in _locate(joined.text[s:e], child_splitter.split_text(joined.text[s:e]), base=s)
        ]
        pieces = _merge_small(joined.text, pieces, settings.child_min_tokens, max_merged)
        for child_text, c_start in pieces:
            if not child_text.strip():
                result.rejected += 1
                continue
            c_end = c_start + len(child_text)
            seg, seg_end = joined.segment_at(c_start), joined.segment_at(max(c_start, c_end - 1))
            index = len(result.accepted)
            c_hash = text_hash(child_text)
            section = joined.section_title(c_start, c_end) or parent.section_title
            result.accepted.append(ChunkSpec(
                id=stable_chunk_id(document_version_id, strategy, index, c_hash),
                chunk_index=index, text=child_text, text_hash=c_hash,
                start_index=c_start, end_index=c_end,
                page=seg.page if seg else None, page_end=seg_end.page if seg_end else None,
                row=seg.row if seg else None,
                level=ChunkLevel.CHILD, parent_id=parent.id, position_in_parent=parent.child_count,
                token_count=estimate_tokens(child_text), section_title=section,
                embed_text=contextual_text(title, section, child_text) if settings.contextual_embeddings else None,
            ))
            parent.child_count += 1
        if parent.child_count:
            result.parents.append(parent)
        # A parent whose children were all blank is dropped (it was counted via its children).
    return result


def build_chunks(
    pages: list[LCDocument], *, document_version_id: str, settings: Settings, file_type: str | None = None,
    title: str | None = None,
) -> ChunkingResult:
    """Chunk one document version with the configured strategy."""
    if settings.chunking_mode == "flat":
        return chunk_pages(pages, document_version_id=document_version_id, settings=settings)
    return chunk_parent_child(pages, document_version_id=document_version_id, settings=settings,
                              file_type=file_type, title=title)
