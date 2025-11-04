import os
from pathlib import Path
from typing import List

from dotenv import load_dotenv


def load_environment() -> None:
    """Load environment variables from a .env file if present.

    Tries, in order:
    - Repo root .env (two levels up from this file)
    - Package-local .env (same dir as this file)
    - Fallback to default search
    """
    package_dir = Path(__file__).resolve().parent
    repo_root = package_dir.parent
    root_env = repo_root / ".env"
    package_env = package_dir / ".env"

    loaded = False
    if root_env.exists():
        loaded = load_dotenv(dotenv_path=root_env)
    if not loaded and package_env.exists():
        loaded = load_dotenv(dotenv_path=package_env)
    if not loaded:
        load_dotenv()


def ensure_dir(path: str) -> None:
    if path and not os.path.exists(path):
        os.makedirs(path, exist_ok=True)


def get_data_dir() -> str:
    data_dir = os.getenv("DATA_DIR", "data")
    ensure_dir(data_dir)
    return data_dir


def top_n_keywords(text: str, n: int = 5) -> list[str]:
    """Naive keyword extractor: picks the most frequent non-trivial tokens.

    This is a lightweight heuristic useful for labeling clusters quickly.
    """
    import re
    from collections import Counter

    tokens = re.findall(r"[A-Za-z][A-Za-z\-']+", text.lower())
    stop = set(
        (
            "the","and","for","with","that","this","from","have","has","are","was","were","you",
            "your","about","into","over","under","while","shall","should","would","could","can","may",
            "of","to","in","on","at","as","by","or","an","a","be","is","it","we","our"
        )
    )
    tokens = [t for t in tokens if t not in stop and len(t) > 2]
    common = Counter(tokens).most_common(n)
    return [w for w, _ in common]

