"""Typed errors that carry the hub's own words through.

The server already writes its refusals for humans - "Add a WHERE clause or a
smaller LIMIT", "'CREATE' is not allowed here. This console reads data". Those
messages are better than anything this layer could invent, so they are passed
through verbatim and only the *type* is added.
"""

from __future__ import annotations

__all__ = [
    "AuthError",
    "ConfigError",
    "DataPlatformError",
    "NotFoundError",
    "QueryError",
    "ScopeError",
    "ServerError",
    "TransportError",
]


class DataPlatformError(Exception):
    """Base for everything this package raises."""


class ConfigError(DataPlatformError):
    """No usable URL or token could be found."""


class AuthError(DataPlatformError):
    """401 - the token is missing, malformed, expired or revoked."""


class ScopeError(DataPlatformError):
    """403 - you are known, but this credential lacks the scope."""


class QueryError(DataPlatformError):
    """400 - the server refused the request. Usually the SQL."""


class NotFoundError(DataPlatformError):
    """404 - no such endpoint or object."""


class ServerError(DataPlatformError):
    """5xx - the hub failed. Not your fault."""


class TransportError(DataPlatformError):
    """The hub could not be reached at all: DNS, TLS, timeout, refused."""


def from_status(status: int, message: str) -> DataPlatformError:
    """Map an HTTP status onto the right exception type."""
    if status == 401:
        return AuthError(
            f"{message}\n\nRun `dphub login` to store a valid token, or set DP_HUB_TOKEN."
        )
    if status == 403:
        return ScopeError(message)
    if status == 404:
        return NotFoundError(message)
    if status >= 500:
        return ServerError(message)
    return QueryError(message)
