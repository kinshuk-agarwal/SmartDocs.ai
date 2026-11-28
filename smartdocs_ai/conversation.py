"""Chat conversations: understanding follow-up questions, answer-style requests and multi-part questions.

A follow-up ("tell me more", "summarize both documents", "who owns it?", "what about Silver?") only
makes sense with the conversation before it. ``resolve_follow_up`` turns it into what to search for:

- rules first (instant, deterministic):
  - a request for more detail repeats the previous question;
  - "both / these / the documents" means the documents the previous answer used;
  - a pronoun ("it", "they", "its") gets the previous question's subject terms;
- a short LLM rewrite only for substitutions the rules cannot express ("what about X?", "same for X",
  "and X?"). If it fails or returns something unusable, the rule result is used.

The model also sees the last turns as context, but every fact must still come from the excerpts.
A question that refers to something without any conversation to resolve it against is left to the
orchestrator, which asks for clarification.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Literal, Sequence

from langchain_core.messages import HumanMessage, SystemMessage

logger = logging.getLogger("smartdocs_ai.conversation")

HISTORY_TURNS = 3  # turns used to resolve a follow-up and given to the model as context
HISTORY_ANSWER_CHARS = 600

PRONOUN_RE = re.compile(r"\b(it|its|it's|they|them|their|theirs|this|that|these|those|he|she|his|her|the former|the latter)\b", re.I)
DOCS_RE = re.compile(r"\b(?:both|these|those|the|all|each|either)\s+(?:\w+\s+)?(?:documents?|files?|docs?|pdfs?|sources?|policies|reports?)\b|"
                     r"\b(?:both|all|each)\s+of\s+them\b|\bthe\s+(?:two|three|above|previous|same)\b|"
                     r"\b(?:summari[sz]e|compare|contrast)\s+(?:them|both)\b", re.I)
DETAIL_RE = re.compile(r"\b(more\s+details?|in\s+(?:more\s+|greater\s+|full\s+)?detail|detailed|elaborate|expand(?:\s+on)?|"
                       r"tell\s+me\s+more|explain\s+(?:further|more|that|this|it)|go\s+deeper|more\s+(?:information|info|depth)|"
                       r"longer|in\s+depth|more\s+thorough(?:ly)?|thoroughly)\b", re.I)
BRIEF_RE = re.compile(r"\b(briefly|in\s+brief|in\s+short|short(?:er)?\s+(?:answer|summary|version)|concise(?:ly)?|tl;?dr|"
                      r"one\s+sentence|in\s+a\s+sentence)\b", re.I)
LENGTH_RE = re.compile(r"\b(?:in|within|under|about|around|approximately|max(?:imum)?|at\s+most|no\s+more\s+than|of)?\s*"
                       r"(\d{1,4})\s*(words?|sentences?|lines?|bullets?|bullet\s+points?|points?|paragraphs?)\b", re.I)
# "all the documents", "every file", "everything": every document the question may search.
ALL_DOCS_RE = re.compile(r"\b(?:all|every|each)\s+(?:of\s+)?(?:the\s+|my\s+|our\s+|these\s+|those\s+)?"
                         r"(?:documents?|files?|docs?|pdfs?|sources?)\b|\b(?:everything|all\s+of\s+them)\b", re.I)
SUBST_RE = re.compile(r"^\s*(?:and\s+|ok(?:ay)?,?\s+|so\s+)?(?:what|how)\s+about\b|^\s*and\s+(?:for|the|what|how|who)\b|"
                      r"\bsame\s+(?:for|with|question\s+for)\b|\binstead\b|^\s*what\s+if\b", re.I)
# Format words: how to answer, not what about. Removed before looking for the question's subject.
FORMAT_RE = re.compile(LENGTH_RE.pattern + r"|" + DETAIL_RE.pattern + r"|" + BRIEF_RE.pattern, re.I)
_CITE_RE = re.compile(r"\s*\[\d+\](?:\[\d+\])*")


@dataclass
class Turn:
    """A previous turn of the conversation (oldest first in a history list)."""
    query: str
    resolved_query: str
    answer: str
    document_ids: list[str] = field(default_factory=list)  # documents the answer cited (or was given)
    clarification: bool = False  # the assistant asked a clarifying question instead of answering


@dataclass
class FollowUp:
    resolved_query: str
    method: Literal["none", "rule", "llm"] = "none"
    reason: str = "standalone question"
    document_ids: list[str] = field(default_factory=list)  # documents carried over from the previous answer
    style: str | None = None  # an answer-length / detail instruction for the model

    def as_dict(self) -> dict[str, Any]:
        return {"resolved_query": self.resolved_query, "method": self.method, "reason": self.reason,
                "document_ids": self.document_ids, "style": self.style}


def strip_format(text: str) -> str:
    """The question without answer-format phrases ("in 200 words", "in more detail", "briefly")."""
    return re.sub(r"\s{2,}", " ", FORMAT_RE.sub(" ", text)).strip()


def answer_style(query: str) -> str | None:
    """An instruction for the answer's length or depth when the question asks for one."""
    m = LENGTH_RE.search(query)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        unit = "bullet points" if unit.startswith(("bullet", "point")) else unit if unit.endswith("s") else unit + "s"
        return f"Write about {n} {unit}, no more."
    if BRIEF_RE.search(query):  # an explicit "briefly" wins over "explain it"
        return "Answer briefly, in one or two sentences."
    if DETAIL_RE.search(query):
        return ("Give a detailed, complete answer: cover every relevant point the excerpts make, with specifics "
                "(names, numbers, conditions), using short paragraphs or bullet points.")
    return None


def _subject_terms(text: str, limit: int = 8) -> list[str]:
    from .orchestration import content_terms  # orchestration imports this module

    seen: list[str] = []
    for t in content_terms(strip_format(text)):
        if t not in seen:
            seen.append(t)
    return seen[:limit]


def _subject_words(text: str, exclude: Sequence[str] = (), identifiers: bool = True, limit: int = 8) -> str:
    """The subject of a question in its own words ("interface INT-004"), for carrying into a follow-up."""
    from .orchestration import content_terms

    keep, skip = set(content_terms(strip_format(text))), {e.casefold() for e in exclude}
    words: list[str] = []
    for w in re.findall(r"[A-Za-z0-9][\w\-./]*[A-Za-z0-9]|[A-Za-z0-9]", strip_format(text)):
        low = w.casefold()
        parts = set(re.split(r"[-./_]", low))
        if not (parts & keep) or low in skip or w in words:
            continue
        if not identifiers and any(c.isdigit() for c in w):
            continue
        words.append(w)
    return " ".join(words[:limit])


_COUNT_WORDS = {"both": 2, "two": 2, "three": 3, "four": 4}


def _document_count(query: str) -> int | None:
    """How many documents a reference names: "both" 2, "this document" 1, "these documents" all (None)."""
    m = re.search(r"\b(both|two|three|four)\b", query, re.I)
    if m:
        return _COUNT_WORDS[m.group(1).lower()]
    if re.search(r"\b(?:this|that|the|previous|same)\s+(?:document|file|doc|pdf|source|policy|report)\b", query, re.I):
        return 1
    return None


def is_follow_up(query: str) -> bool:
    return bool(PRONOUN_RE.search(query) or DOCS_RE.search(query) or DETAIL_RE.search(query) or SUBST_RE.search(query))


STANDALONE_TERMS = 3  # a question naming this many subject words of its own is a new question


def _recent_documents(history: Sequence[Turn], wanted: int | None) -> list[str]:
    """Documents the conversation has been about, most recent turn first ("both of them" after two
    one-document summaries means those two documents)."""
    docs: list[str] = []
    for turn in reversed(history):
        for d in turn.document_ids:
            if d not in docs:
                docs.append(d)
        if wanted is None or len(docs) >= wanted:
            break
    return docs[:wanted] if wanted else docs


def resolve_follow_up(query: str, history: Sequence[Turn], llm: Any = None) -> FollowUp:
    """What a question means given the conversation before it (``history``: oldest first; only turns
    that were answered, so a mistyped or refused question never colours the next one)."""
    style = answer_style(query)
    if history and history[-1].clarification:
        # The last turn asked "which document?": a short reply ("all documents", "the runbook")
        # answers it, so it completes that question instead of standing alone.
        if len(_subject_terms(query)) < STANDALONE_TERMS:
            pending = history[-1].query.rstrip(" ?")
            return FollowUp(f"{pending} ({query.strip()})", "rule", "answers the clarifying question", [],
                            style or answer_style(pending))
    history = [t for t in history if not t.clarification]
    if not history or not is_follow_up(query):
        return FollowUp(query, style=style)
    prev = history[-1]
    own = _subject_terms(query)
    if len(own) >= STANDALONE_TERMS and not SUBST_RE.search(query):
        # "What do the documents say about payment credential rotation?" says what it is about:
        # it is a new question, whatever the chat was about before (any domain, any document).
        return FollowUp(query, style=style)
    docs = list(dict.fromkeys(prev.document_ids))

    if DETAIL_RE.search(query) and not own and not SUBST_RE.search(query):
        return FollowUp(prev.resolved_query, "rule", "asks for more detail on the previous answer", docs, style)
    if DOCS_RE.search(query) and len(own) <= 1 and not ALL_DOCS_RE.search(query):
        # "summarize both of them": the documents of the last turns (most-cited first within a turn).
        found = _recent_documents(history, _document_count(query) or (2 if re.search(r"\bthem\b", query, re.I) else None))
        if found:
            return FollowUp(query, "rule", "refers to the documents discussed earlier in this chat", found, style)
    if SUBST_RE.search(query):
        rewritten = _llm_rewrite(query, history, llm) if llm is not None else None
        if rewritten:
            return FollowUp(rewritten, "llm", "follow-up rewritten as a standalone question", [], style)
        # Rule fallback: keep the previous subject but not its identifiers ("what about INT-005?"
        # after a question about INT-004 must not search for INT-004).
        carried = _subject_words(prev.resolved_query, exclude=query.split(), identifiers=False)
        merged = f"{query} ({carried})" if carried else query
        return FollowUp(merged, "rule", "combined with the previous question's subject", [], style)
    if PRONOUN_RE.search(query) or DOCS_RE.search(query):
        carried = _subject_words(prev.resolved_query, exclude=query.split())
        if not carried:
            return FollowUp(query, style=style)
        return FollowUp(f"{query} ({carried})", "rule", "pronoun resolved with the previous question's subject",
                        docs if len(own) <= 1 else [], style)
    return FollowUp(query, style=style)


REWRITE_PROMPT = (
    "Rewrite the user's follow-up question as one standalone question, using the conversation to fill in what it "
    "refers to. Keep the user's wording where possible. Reply with the rewritten question only, on one line, "
    "without quotes or explanations."
)


def _llm_rewrite(query: str, history: Sequence[Turn], llm: Any) -> str | None:
    from .guard import neutralize, screen_query

    convo = "\n".join(f"User: {neutralize(t.query)}\nAssistant: {neutralize(_clean_answer(t.answer)[:300])}"
                       for t in history[-2:])
    try:
        out = llm.invoke([SystemMessage(content=REWRITE_PROMPT),
                          HumanMessage(content=f"Conversation:\n{convo}\n\nFollow-up question: {query}")])
    except Exception:
        logger.warning("Follow-up rewrite failed; using the rule-based interpretation", exc_info=True)
        return None
    text = (out.content if isinstance(out.content, str) else str(out.content)).strip().strip('"').strip()
    line = text.splitlines()[0].strip() if text else ""
    if not (3 <= len(line) <= 300) or line.casefold() == query.strip().casefold():
        return None
    if screen_query(line).blocked:  # a rewrite steered by injected text is not used
        return None
    return line


def _clean_answer(answer: str) -> str:
    return _CITE_RE.sub("", answer or "").strip()


def history_messages(history: Sequence[Turn]) -> str:
    """The recent conversation as context for the answer prompt (citation markers removed: the
    excerpt numbers of earlier answers do not match this answer's excerpts)."""
    from .guard import neutralize

    answered = [t for t in history if t.answer and not t.clarification]
    lines = [f"User: {neutralize(t.query)}\nAssistant: {neutralize(_clean_answer(t.answer)[:HISTORY_ANSWER_CHARS])}"
             for t in answered[-2:]]
    return "\n".join(lines)


# ------------------------------------------------------------------------------ multi-part questions

_PART_SPLIT = re.compile(
    r"\s*(?:[,;?]\s*(?:and\s+|or\s+|also\s+)?|\s+and\s+(?:also\s+)?)"
    r"(?=(?:what|how|which|who|whom|when|where|why|is|are|does|do|did|can|could|should|will|must)\b)", re.I)


def split_question(query: str, max_parts: int = 4) -> list[str]:
    """Sub-questions of a question that asks several things at once, each with the question's
    leading statements as context; [] for a single question."""
    sentences = re.split(r"(?<=[.?!])\s+", query.strip())
    context = " ".join(s for s in sentences if not s.rstrip().endswith("?"))
    asked = " ".join(s for s in sentences if s.rstrip().endswith("?")) or query
    parts: list[str] = []
    for p in _PART_SPLIT.split(asked):
        p = p.strip(" ,;?")
        if not p:
            continue
        if parts and len(_subject_terms(p)) < 2:  # "... and how fast?" belongs to the part before it
            parts[-1] = f"{parts[-1]} {p}"
        else:
            parts.append(p)
    if len(parts) < 2:
        return []
    subject = _subject_words(parts[0])  # "... and which vendor provides it" is about the first part's subject
    if not context:  # with a leading statement, that statement is what the pronouns refer to
        parts = [f"{p} ({subject})" if i and subject and PRONOUN_RE.search(p) and len(_subject_terms(p)) < 3 else p
                 for i, p in enumerate(parts)]
    # The leading statement ("We are onboarding a Gold customer.") only helps parts without a subject of
    # their own ("what availability do they get"); prefixed to every part it pulls all of them to one topic.
    return [f"{context} {p}".strip() if len(_subject_terms(p)) < 3 else p for p in parts[:max_parts]]
