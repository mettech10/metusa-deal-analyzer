"""API errors for the Deal Advisor. Handlers map these to JSON."""

from __future__ import annotations


class AdvisorError(Exception):
    status = 500
    code = "internal_error"

    def __init__(self, message: str, **extra):
        super().__init__(message)
        self.message = message
        self.extra = extra


class ValidationError(AdvisorError):
    status = 400
    code = "validation_error"


class NotFoundError(AdvisorError):
    status = 404
    code = "not_found"


class RateLimitError(AdvisorError):
    status = 429
    code = "rate_limited"


class AdvisorUnavailable(AdvisorError):
    status = 502
    code = "advisor_unavailable"


class StoreUnavailable(AdvisorError):
    status = 503
    code = "storage_unavailable"
