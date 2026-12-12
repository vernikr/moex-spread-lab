"""Typed HTTP/TLS classification shared by ISS request boundaries."""

from __future__ import annotations

import ssl

from moex_spread_lab.core.constants import (
    HTTP_STATUS_CLIENT_TIMEOUT,
    HTTP_STATUS_FORBIDDEN,
    HTTP_STATUS_NOT_FOUND,
    HTTP_STATUS_RATE_LIMITED,
    HTTP_STATUS_SERVER_ERROR_MAX,
    HTTP_STATUS_SERVER_ERROR_MIN,
    HTTP_STATUS_TOO_EARLY,
    HTTP_STATUS_UNAUTHORIZED,
)


def http_failure_code(status: int) -> str:
    if status == HTTP_STATUS_NOT_FOUND:
        return "not_exists"
    if status in {HTTP_STATUS_UNAUTHORIZED, HTTP_STATUS_FORBIDDEN}:
        return "source_refused"
    if (
        status
        in {
            HTTP_STATUS_CLIENT_TIMEOUT,
            HTTP_STATUS_TOO_EARLY,
            HTTP_STATUS_RATE_LIMITED,
        }
        or HTTP_STATUS_SERVER_ERROR_MIN <= status <= HTTP_STATUS_SERVER_ERROR_MAX
    ):
        return "retryable"
    return "invalid_data"


def is_tls_failure(exc: BaseException) -> bool:
    """Inspect typed exception causes/wrappers; never classify by message text."""
    pending = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, ssl.SSLError):
            return True
        for nested in (
            getattr(current, "reason", None),
            current.__cause__,
            current.__context__,
        ):
            if isinstance(nested, BaseException):
                pending.append(nested)
    return False


def transport_failure_code(exc: BaseException) -> str:
    return "tls_error" if is_tls_failure(exc) else "retryable"
