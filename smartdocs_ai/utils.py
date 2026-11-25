from __future__ import annotations

import re
from collections import Counter

_STOPWORDS = frozenset(
    (
        "the", "and", "for", "with", "that", "this", "from", "have", "has", "are", "was", "were", "you",
        "your", "about", "into", "over", "under", "while", "shall", "should", "would", "could", "can", "may",
        "of", "to", "in", "on", "at", "as", "by", "or", "an", "a", "be", "is", "it", "we", "our",
    )
)


def top_n_keywords(text: str, n: int = 5) -> list[str]:
    """Naive keyword extractor: picks the most frequent non-trivial tokens.

    This is a lightweight heuristic useful for labeling clusters quickly.
    """
    tokens = re.findall(r"[A-Za-z][A-Za-z\-']+", text.lower())
    tokens = [t for t in tokens if t not in _STOPWORDS and len(t) > 2]
    return [w for w, _ in Counter(tokens).most_common(n)]
