"""Application errors and their HTTP mapping.

Every error response has the shape ``{"detail": str, "code": str, ...context}``.
``detail`` keeps FastAPI's default key so existing clients keep working.
"""
from __future__ import annotations

from typing import Any


class AppError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, *, status_code: int | None = None, code: str | None = None, **context: Any):
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        if code is not None:
            self.code = code
        self.context = context

    def to_body(self) -> dict[str, Any]:
        return {"detail": self.message, "code": self.code, **self.context}


class UploadError(AppError):
    code = "invalid_upload"


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class ForbiddenError(AppError):
    status_code = 403
    code = "forbidden"


class LLMError(AppError):
    status_code = 502
    code = "llm_provider_error"


class VectorIndexError(AppError):
    status_code = 502
    code = "vector_index_error"


class IndexConfigurationError(AppError):
    status_code = 500
    code = "index_configuration_error"


class StorageError(AppError):
    """A server-side filesystem operation failed (details are logged, never returned)."""

    status_code = 500
    code = "storage_error"


class EmbeddingProviderError(AppError):
    status_code = 502
    code = "embedding_provider_error"


# Messages returned to clients for failures we did not anticipate. The raw
# exception (which can contain absolute paths, usernames or provider payloads)
# goes to the server log only.
INTERNAL_ERROR_MESSAGE = "Internal server error"


def client_message(exc: BaseException, fallback: str) -> str:
    """Client-safe text for ``exc``: our own errors keep their message, anything else gets ``fallback``."""
    if isinstance(exc, AppError):
        return exc.message
    return fallback
