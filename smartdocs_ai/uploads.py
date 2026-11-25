"""Upload validation and safe on-disk storage.

The original implementation joined the client-supplied filename onto the data
directory, which allowed path traversal (``../../x``) and absolute paths. Here
the filename is reduced to a safe basename, the final path is verified to be
inside the data directory, and files are created exclusively (``"xb"``) so
concurrent uploads with the same name cannot overwrite each other.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path, PurePosixPath

from .errors import UploadError

SUPPORTED_EXTS = frozenset({".pdf", ".txt", ".md", ".csv"})
TEXT_EXTS = frozenset({".txt", ".md", ".csv"})
MAX_FILENAME_LENGTH = 150
_UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._ -]")
_WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
)


def sanitize_filename(raw: str | None) -> str:
    """Reduce a client filename to a safe basename, or raise ``UploadError``."""
    if not raw:
        raise UploadError("Filename is required")
    name = unicodedata.normalize("NFKC", raw)
    # Treat both separators as path separators and keep only the final component.
    name = PurePosixPath(name.replace("\\", "/")).name
    name = "".join(ch for ch in name if ch.isprintable())
    name = _UNSAFE_CHARS.sub("_", name).strip(" .")
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem.strip(" ._"):
        raise UploadError(f"Invalid filename: {raw!r}")
    if stem.lower() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    stem = stem[: MAX_FILENAME_LENGTH - len(ext) - 1]
    return f"{stem}.{ext.lower()}"


def validate_content(filename: str, content: bytes, max_bytes: int) -> None:
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTS:
        raise UploadError(f"Unsupported file type: {ext or '(none)'}")
    if len(content) == 0:
        raise UploadError(f"File is empty: {filename}")
    if len(content) > max_bytes:
        raise UploadError(
            f"File {filename} exceeds the maximum upload size of {max_bytes // (1024 * 1024)} MB",
            status_code=413,
            code="file_too_large",
        )
    if ext == ".pdf" and not content.lstrip()[:5] == b"%PDF-":
        raise UploadError(f"File {filename} is not a valid PDF")
    if ext in TEXT_EXTS:
        try:
            content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise UploadError(f"File {filename} is not valid UTF-8 text") from exc


def content_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def store_file(data_dir: Path, filename: str, content: bytes) -> Path:
    """Write ``content`` under ``data_dir`` using a unique name; never overwrites."""
    data_dir = data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    stem, ext = Path(filename).stem, Path(filename).suffix
    for n in range(10_000):
        candidate = (data_dir / (filename if n == 0 else f"{stem}_{n}{ext}")).resolve()
        if candidate.parent != data_dir:  # defence in depth; sanitize_filename should prevent this
            raise UploadError(f"Invalid filename: {filename!r}")
        try:
            with open(candidate, "xb") as fh:
                fh.write(content)
            return candidate
        except FileExistsError:
            continue
    raise UploadError(f"Could not allocate a unique name for {filename}", status_code=409, code="conflict")
