"""
Typed Application Exceptions for Unified Error Envelopes, Provider & Quota Failures
"""

from typing import Any, List, Optional


class AppException(RuntimeError):
    """Base application exception inheriting from RuntimeError for backward compatibility."""
    status_code: int = 500
    error_code: str = "internal_error"
    details: Optional[List[Any]] = None
    retry_after: Optional[int] = None

    def __init__(
        self,
        message: str = "An internal server error occurred.",
        *,
        status_code: Optional[int] = None,
        error_code: Optional[str] = None,
        details: Optional[List[Any]] = None,
        retry_after: Optional[int] = None,
    ):
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        if error_code is not None:
            self.error_code = error_code
        if details is not None:
            self.details = details
        if retry_after is not None:
            self.retry_after = retry_after


class RequestValidationError(AppException):
    """Raised when an incoming HTTP payload or query parameter fails validation (HTTP 400)."""
    status_code = 400
    error_code = "invalid_request"

    def __init__(self, message: str = "Invalid request", *, details: Optional[List[Any]] = None):
        super().__init__(message, status_code=400, error_code="invalid_request", details=details)


class UnsupportedMediaTypeError(AppException):
    """Raised when a non-empty POST/PUT/PATCH body is not application/json (HTTP 415)."""
    status_code = 415
    error_code = "unsupported_media_type"

    def __init__(self, message: str = "Content-Type must be application/json"):
        super().__init__(message, status_code=415, error_code="unsupported_media_type")


class NotFoundError(AppException):
    """Raised when a requested resource does not exist in the caller's tenant scope (HTTP 404)."""
    status_code = 404
    error_code = "not_found"

    def __init__(self, message: str = "Resource not found"):
        super().__init__(message, status_code=404, error_code="not_found")


class ConflictError(AppException):
    """Raised on idempotency key mismatch or concurrent in-flight duplicate (HTTP 409)."""
    status_code = 409
    error_code = "conflict"

    def __init__(self, message: str = "Request conflict"):
        super().__init__(message, status_code=409, error_code="conflict")


class RequestTimeoutError(AppException):
    """Raised when a request or background job exceeds its wall-clock deadline budget (HTTP 504)."""
    status_code = 504
    error_code = "request_timeout"

    def __init__(self, message: str = "Request deadline exceeded"):
        super().__init__(message, status_code=504, error_code="request_timeout")


class UpstreamProviderError(AppException):
    """Raised when an upstream AI provider (e.g. Gemini) encounters a server error or network failure."""
    status_code = 502
    error_code = "upstream_provider_error"

    def __init__(self, message: str = "Upstream provider error", status_code: int = 502):
        super().__init__(message, status_code=status_code, error_code="upstream_provider_error")


class PersistenceError(AppException):
    """The result could not be durably stored; do not claim a successful audit record."""
    status_code = 503
    error_code = "persistence_unavailable"


class ForbiddenError(AppException):
    """Raised when an authenticated user lacks role permission or violates governance policy."""
    status_code = 403
    error_code = "forbidden"

    def __init__(self, message: str = "Forbidden", error_code: str = "forbidden"):
        super().__init__(message, status_code=403, error_code=error_code)


class MakerCheckerError(ForbiddenError):
    """Raised when the creator of a decision attempts to self-approve or self-reject it."""
    def __init__(self, message: str = "Maker-checker violation: creators cannot review their own decisions."):
        super().__init__(message, error_code="maker_checker_violation")


class UpstreamRateLimitError(AppException):
    """Raised when an upstream AI provider rate limit is encountered (HTTP 429)."""
    status_code = 429
    error_code = "rate_limit_exceeded"

    def __init__(self, message: str = "Upstream rate limit exceeded", retry_after: int = 60):
        super().__init__(message, status_code=429, error_code="rate_limit_exceeded", retry_after=retry_after)


class GlobalQuotaExhaustedError(UpstreamRateLimitError):
    """Raised when host-wide daily Gemini call budget has been fully consumed."""
    def __init__(self, message: str = "Global daily Gemini API quota reached", retry_after: int = 60):
        super().__init__(message, retry_after=retry_after)
