"""Where the URL and token come from.

Resolution order, first hit wins:

1. arguments passed to :class:`~dp_client.client.Hub`
2. ``DP_HUB_URL`` / ``DP_HUB_TOKEN`` in the environment
3. ``~/.config/dp/config.toml`` (or ``$DP_CONFIG_HOME/config.toml``)

Environment beats the file so a CI job can override a developer's saved login
without touching their home directory.
"""

from __future__ import annotations

import contextlib
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from dp_client.errors import ConfigError

__all__ = ["Config", "config_path", "load_config", "save_config"]


def config_path() -> Path:
    base = os.environ.get("DP_CONFIG_HOME")
    if base:
        return Path(base).expanduser() / "config.toml"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    root = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return root / "dp" / "config.toml"


@dataclass
class Config:
    url: str = ""
    token: str = ""

    def require_url(self) -> str:
        if not self.url:
            raise ConfigError(
                "No hub URL configured. Pass Hub('https://...'), set DP_HUB_URL, "
                f"or run `dphub login` to write {config_path()}."
            )
        return self.url.rstrip("/")


def load_config() -> Config:
    cfg = Config()

    path = config_path()
    if path.is_file():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, OSError) as exc:
            raise ConfigError(f"{path} could not be read: {exc}") from None
        cfg.url = str(data.get("url") or "")
        cfg.token = str(data.get("token") or "")

    # Environment wins, so CI can override a saved login.
    cfg.url = os.environ.get("DP_HUB_URL") or cfg.url
    cfg.token = os.environ.get("DP_HUB_TOKEN") or cfg.token
    return cfg


def save_config(url: str, token: str) -> Path:
    """Write the login file with owner-only permissions."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    def quote(value: str) -> str:
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

    body = (
        "# Written by `dphub login`. Contains an API token - keep it private.\n"
        f"url = {quote(url.rstrip('/'))}\n"
        f"token = {quote(token)}\n"
    )
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text(body, encoding="utf-8")
    # Some filesystems have no mode bits; a failure here is not worth aborting a
    # login over, but the file must never be world-readable where it can be.
    with contextlib.suppress(OSError):
        tmp.chmod(0o600)
    tmp.replace(path)
    with contextlib.suppress(OSError):
        path.parent.chmod(0o700)
    return path
