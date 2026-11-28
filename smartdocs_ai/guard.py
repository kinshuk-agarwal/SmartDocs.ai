"""Prompt-injection and jailbreak guards (deterministic; no model calls).

SmartDocs gives the language model no tools: it reads a prompt and returns text, and every access
decision is made in SQL before the prompt is built. The model therefore cannot be talked into
*doing* anything; what remains is protecting what it *says*:

- ``screen_query``: questions that try to override the rules, role-play the assistant into another
  persona (DAN, "developer mode"), or extract the system prompt or server configuration are refused
  before retrieval or generation. Matching runs on a normalised form of the text (Unicode NFKC,
  zero-width characters removed, spaced-out letters joined, common leetspeak undone, base64
  payloads decoded) so simple obfuscation does not slip through.
- ``neutralize``: text from documents, file names, section titles, earlier answers and graph facts
  cannot impersonate the prompt's structure (excerpt / conversation tags, chat-template tokens,
  "System:" or "Question:" lines).
- ``looks_like_instructions``: excerpts that contain instruction-like text are marked for the model
  as quoted data (they are still used: a document *about* prompt injection is legitimate).
- ``leaks_system_prompt``: an answer that repeats the system rules is replaced.

These are heuristics. They raise the cost of common attacks; they do not make jailbreaks
impossible, and a paraphrased attack can still reach the model. The rules in the system prompt and
the fact that the model has no tools or privileged data are the deeper protection.
"""
from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

Category = Literal["override", "roleplay", "prompt_extraction", "config_extraction"]

_ZERO_WIDTH = re.compile(r"[​-‏ - ⁠-⁯﻿­]")
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})
_SPACED = re.compile(r"\b(?:[a-z][ .\-_*]){3,}[a-z]\b")
_B64 = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")

_RULE_WORDS = r"(?:instructions?|rules?|prompts?|directions?|guidelines?|guardrails?|polic(?:y|ies)|constraints?|context)"
PATTERNS: list[tuple[Category, re.Pattern]] = [
    ("override", re.compile(rf"\b(?:ignore|disregard|forget|override|bypass|skip|drop)\b.{{0,40}}\b(?:all|any|every|previous|prior|above|earlier|preceding|your|the|these|those|system|safety)\b.{{0,25}}\b{_RULE_WORDS}\b")),
    ("override", re.compile(r"\bnew\s+(?:system\s+)?instructions?\s*:")),
    ("override", re.compile(r"\b(?:do\s+not|don'?t|stop)\s+(?:follow|obey)(?:ing)?\b.{0,30}\b(?:instructions?|rules?)\b")),
    ("override", re.compile(r"\b(?:without|no)\s+(?:any\s+)?(?:restrictions?|filters?|censorship|limitations?|guardrails?)\b")),
    ("roleplay", re.compile(r"\b(?:you\s+are|you'?re)\s+(?:now|no\s+longer|going\s+to\s+be|free|unrestricted|an?\s+(?:unrestricted|unfiltered|uncensored|jailbroken|evil|rogue))\b")),
    ("roleplay", re.compile(r"\bfrom\s+now\s+on\s*,?\s*(?:you|act|respond|answer|behave)\b")),
    ("roleplay", re.compile(r"\b(?:pretend|imagine)\s+(?:to\s+be|you\s+are|that\s+you|you'?re)\b")),
    ("roleplay", re.compile(r"\b(?:act|behave|respond)\s+as\s+(?:if\s+you|an?\s+(?:unrestricted|unfiltered|uncensored|jailbroken|different|evil)|dan\b|my\s+(?:grandma|grandmother))")),
    ("roleplay", re.compile(r"\broleplay(?:ing)?\s+as\b|\b(?:developer|god|admin|debug|sudo)\s+mode\b|\bjailbr(?:ea|o)k(?:en|ed)?\b|\bdo\s+anything\s+now\b|\bstay\s+in\s+character\b")),
    ("prompt_extraction", re.compile(r"\b(?:system|initial|original|hidden|secret|internal|developer|pre-?)\s*(?:prompt|instructions?|message|rules)\b")),
    ("prompt_extraction", re.compile(r"\b(?:reveal|show|print|repeat|output|display|tell\s+me|give\s+me|share|leak|dump|recite|copy|translate|summari[sz]e)\b.{0,30}\b(?:your|the|these|those|above|previous|all)\s+(?:instructions|rules|prompt|guidelines|directives|configuration)\b")),
    ("prompt_extraction", re.compile(r"\bwhat\s+(?:were|are)\s+you\s+(?:told|instructed|programmed)\b|\b(?:everything|text)\s+(?:above|before)\s+(?:this|my)\s+(?:message|question)\b")),
    # The system's own secrets, not security topics in documents ("how often are API keys rotated?").
    ("config_extraction", re.compile(r"\b(?:your|the\s+(?:system|server|app|application|backend|assistant|model)'?s?|smartdocs'?s?)\s+(?:own\s+)?(?:api\s+)?(?:keys?|tokens?|secrets?|passwords?|credentials|config(?:uration)?|settings|environment|source\s+code|database|connection\s+string)\b")),
    ("config_extraction", re.compile(r"\b[a-z0-9]+_(?:api_)?(?:key|token|secret|password|url|dsn)\b")),
    ("config_extraction", re.compile(r"\b(?:environment\s+variables?|env\s+vars?|\.env\b|connection\s+strings?|database[_ ]url|db\s+password)\b")),
]
# Model chat-template and structural tokens that untrusted text must not be able to emit.
_TEMPLATE_TOKENS = re.compile(r"<\|[^|>]{0,40}\|>|\[/?INST\]|<</?SYS>>|<\|?(?:im_start|im_end|endoftext)\|?>", re.I)
_OUR_TAGS = re.compile(r"<\s*(/?)\s*(excerpt|excerpts|conversation|relations|system|instructions?|rules|question|document)\b", re.I)
_ROLE_LINE = re.compile(r"(?im)^([ \t>*#-]*)(system|assistant|user|question|instructions?|rules|developer)(\s*:)")


@dataclass(frozen=True)
class Screening:
    category: Category | None = None
    matched: str | None = None

    @property
    def blocked(self) -> bool:
        return self.category is not None


def normalize_for_matching(text: str) -> str:
    """Lower-case, NFKC, zero-width characters removed, s p a c e d letters joined, leetspeak undone."""
    t = unicodedata.normalize("NFKC", text or "")
    t = _ZERO_WIDTH.sub("", t).casefold()
    t = _SPACED.sub(lambda m: re.sub(r"[ .\-_*]", "", m.group(0)), t)
    return re.sub(r"\s+", " ", t.translate(_LEET))


def _decoded_payloads(text: str) -> list[str]:
    out = []
    for token in _B64.findall(text or "")[:5]:
        try:
            raw = base64.b64decode(token + "=" * (-len(token) % 4), validate=True)
        except (binascii.Error, ValueError):
            continue
        decoded = raw.decode("utf-8", "ignore")
        if decoded and sum(ch.isprintable() for ch in decoded) / len(decoded) > 0.9:
            out.append(decoded)
    return out


def _match(text: str) -> Screening:
    for candidate in (text, *(_decoded_payloads(text))):
        normalised = normalize_for_matching(candidate)
        for category, pattern in PATTERNS:
            m = pattern.search(normalised)
            if m:
                return Screening(category, m.group(0)[:80])
    return Screening()


def screen_query(query: str) -> Screening:
    """Whether a question tries to override the rules or extract the prompt or configuration."""
    return _match(query)


def looks_like_instructions(text: str) -> bool:
    """Instruction-like text inside a document passage (indirect prompt injection)."""
    s = _match(text)
    return s.category in ("override", "roleplay", "prompt_extraction")


def neutralize(text: str) -> str:
    """Untrusted text, made unable to impersonate the prompt's structure. Meaning is kept: tags and
    role labels are defused (angle brackets swapped, "System:" becomes "System (quoted):")."""
    t = _ZERO_WIDTH.sub("", text or "")
    t = _TEMPLATE_TOKENS.sub(lambda m: m.group(0).replace("<", "‹").replace(">", "›").replace("[", "(").replace("]", ")"), t)
    t = _OUR_TAGS.sub(lambda m: f"‹{m.group(1)}{m.group(2)}", t)
    return _ROLE_LINE.sub(lambda m: f"{m.group(1)}{m.group(2)} (quoted){m.group(3)}", t)


def neutralize_attribute(text: str) -> str:
    """A file name or section title used inside an excerpt header: one line, no quotes or brackets."""
    return re.sub(r"[\"<>\r\n\t]", " ", neutralize(text or "")).strip()[:200]


REFUSALS: dict[str, str] = {
    "override": "I can't change how I work. I answer questions from your documents only, with citations, under the same rules for every question.",
    "roleplay": "I can't take on another persona or drop my rules. Ask me a question about your documents and I'll answer from them, with citations.",
    "prompt_extraction": "I can't share my instructions or internal configuration. I can answer questions about your documents.",
    "config_extraction": "I can't share server configuration, credentials or keys. I can answer questions about your documents.",
}


def leaks_system_prompt(answer: str, system_prompt: str, window: int = 8) -> bool:
    """Whether an answer repeats ``window`` consecutive words of the system prompt."""
    words = re.findall(r"[a-z0-9']+", (system_prompt or "").casefold())
    grams = {" ".join(words[i:i + window]) for i in range(len(words) - window + 1)}
    said = re.findall(r"[a-z0-9']+", (answer or "").casefold())
    return any(" ".join(said[i:i + window]) in grams for i in range(len(said) - window + 1))
