"""Python client for the data platform hub.

    from dp_client import Hub

    hub = Hub()                                        # url + token from config
    df = hub.sql("SELECT * FROM gold.mart_daily_nav")   # -> pandas.DataFrame

Your token acts as you: the same schemas and the same permissions you have in
the web console, and nothing more. Tokens are read-only unless write was
granted when they were created.
"""

from dp_client.client import Hub
from dp_client.errors import (
    AuthError,
    ConfigError,
    DataPlatformError,
    NotFoundError,
    QueryError,
    ScopeError,
    ServerError,
    TransportError,
)

__version__ = "0.1.0"

__all__ = [
    "AuthError",
    "ConfigError",
    "DataPlatformError",
    "Hub",
    "NotFoundError",
    "QueryError",
    "ScopeError",
    "ServerError",
    "TransportError",
    "__version__",
]
