"""API tokens, so a script can prove who it is.

The web console gets its identity from an SSO reverse proxy setting a header.
A Python process cannot produce that header, and if it could the header would
be worthless as a credential - so anything reaching the hub from a script needs
something else. That is what this module is.

A token is a bearer credential that resolves to exactly the user who created
it, with the same private schema, the same shared schemas and the same
ownership rules as their browser session. It grants no new capability; it only
lets an existing one be reached without a browser.

Three properties are load-bearing:

- **Read-only unless write is granted at creation.** The default scope is
  ``read``. A leaked token can query and download; it cannot save or delete a
  view.
- **A token cannot mint another token.** Creating one requires an interactive
  session (see ``via`` on :class:`dp_hub.identity.User`), so a leaked token can
  never widen its own scope or extend its own life.
- **The secret is shown once.** Only a hash is stored, so a compromised
  ``DP_WORK_ROOT`` yields no usable credentials.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("dp_hub.tokens")

__all__ = ["READ", "SCOPES", "WRITE", "IssuedToken", "TokenError", "TokenRecord", "TokenStore"]

READ = "read"
WRITE = "write"
SCOPES = frozenset({READ, WRITE})

PREFIX_CHARS = 12
_TOKEN_RE = re.compile(rf"^dp_([A-Za-z0-9_-]{{{PREFIX_CHARS}}})_([A-Za-z0-9_-]{{20,}})$")
_SAFE_PREFIX = re.compile(rf"^[A-Za-z0-9_-]{{{PREFIX_CHARS}}}$")

# Writing last_used_at on every request would put a file write on the hot path
# of every query. Five-minute granularity is plenty to spot a stale token.
LAST_USED_GRANULARITY = 300.0

DEFAULT_EXPIRY_DAYS = 90
MAX_EXPIRY_DAYS = 365


class TokenError(Exception):
    """A token was refused. The message is safe to show a caller."""


@dataclass
class TokenRecord:
    """What is stored. Never contains the secret itself."""

    prefix: str
    hash: str
    owner: str
    name: str
    scopes: tuple[str, ...] = (READ,)
    created_at: float = 0.0
    expires_at: float | None = None
    last_used_at: float | None = None
    revoked: bool = False

    @property
    def expired(self) -> bool:
        return self.expires_at is not None and time.time() >= self.expires_at

    @property
    def active(self) -> bool:
        return not self.revoked and not self.expired

    def to_json(self) -> dict[str, Any]:
        return {
            "prefix": self.prefix,
            "hash": self.hash,
            "owner": self.owner,
            "name": self.name,
            "scopes": list(self.scopes),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "last_used_at": self.last_used_at,
            "revoked": self.revoked,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> TokenRecord:
        return cls(
            prefix=str(raw["prefix"]),
            hash=str(raw["hash"]),
            owner=str(raw.get("owner", "")),
            name=str(raw.get("name", "")),
            scopes=tuple(raw.get("scopes") or (READ,)),
            created_at=float(raw.get("created_at") or 0.0),
            expires_at=raw.get("expires_at"),
            last_used_at=raw.get("last_used_at"),
            revoked=bool(raw.get("revoked", False)),
        )

    def as_public_json(self) -> dict[str, Any]:
        """Everything except the hash - safe to return over the API."""
        return {
            "prefix": self.prefix,
            "owner": self.owner,
            "name": self.name,
            "scopes": list(self.scopes),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "last_used_at": self.last_used_at,
            "revoked": self.revoked,
            "expired": self.expired,
            "active": self.active,
        }


@dataclass
class IssuedToken:
    """A freshly minted token. ``secret`` exists only in this object, once."""

    record: TokenRecord
    secret: str = field(repr=False)

    def as_json(self) -> dict[str, Any]:
        body = self.record.as_public_json()
        body["token"] = self.secret
        body["note"] = "Copy this now - it is not stored and cannot be shown again."
        return body


def _hash_secret(secret: str) -> str:
    """SHA-256, deliberately - not argon2 or bcrypt.

    Those exist to slow an attacker down over a *low-entropy* secret that a
    human chose. This secret is 256 bits straight from the OS CSPRNG, so there
    is no dictionary to grind through and nothing for a work factor to buy. A
    plain digest is the correct primitive here, and it costs no dependency.
    """
    return hashlib.sha256(secret.encode()).hexdigest()


def _normalise_scopes(scopes: object) -> tuple[str, ...]:
    if scopes is None:
        return (READ,)
    if isinstance(scopes, str):
        scopes = [scopes]
    wanted = {str(s).strip().lower() for s in scopes if str(s).strip()}
    unknown = wanted - SCOPES
    if unknown:
        raise TokenError(
            f"Unknown scope {sorted(unknown)[0]!r}. Valid scopes are: {', '.join(sorted(SCOPES))}."
        )
    # read is implied by write, and a token with no scope at all is useless.
    wanted.add(READ)
    return tuple(sorted(wanted))


class TokenStore:
    """Reads and writes token records under one directory."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        # Nothing here is a usable credential, but the directory listing alone
        # tells an attacker who has tokens and when they expire.
        with contextlib.suppress(OSError):
            self.root.chmod(0o700)
        self._lock = threading.Lock()

    # -- paths -------------------------------------------------------------

    def _path(self, prefix: str) -> Path:
        if not _SAFE_PREFIX.match(prefix or ""):
            raise TokenError("That is not a valid token id.")
        return self.root / f"{prefix}.json"

    # -- issuing -----------------------------------------------------------

    def issue(
        self,
        *,
        owner: str,
        name: str,
        scopes: object = None,
        expires_days: int | None = DEFAULT_EXPIRY_DAYS,
    ) -> IssuedToken:
        """Mint a token. The secret is returned here and never stored."""
        if not owner:
            raise TokenError("A token needs an owner.")
        name = (name or "").strip()[:100] or "unnamed"
        wanted = _normalise_scopes(scopes)

        if expires_days is not None:
            if expires_days <= 0:
                raise TokenError("Expiry must be at least one day.")
            if expires_days > MAX_EXPIRY_DAYS:
                raise TokenError(f"Expiry cannot exceed {MAX_EXPIRY_DAYS} days.")

        now = time.time()
        prefix = secrets.token_urlsafe(16)[:PREFIX_CHARS]
        secret = secrets.token_urlsafe(32)
        full = f"dp_{prefix}_{secret}"

        record = TokenRecord(
            prefix=prefix,
            hash=_hash_secret(secret),
            owner=owner,
            name=name,
            scopes=wanted,
            created_at=now,
            expires_at=None if expires_days is None else now + expires_days * 86400,
        )
        self._write(record)
        log.info("issued token %s for %s (scopes=%s)", prefix, owner, ",".join(wanted))
        return IssuedToken(record=record, secret=full)

    def _write(self, record: TokenRecord) -> None:
        path = self._path(record.prefix)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record.to_json(), indent=2), encoding="utf-8")
        with contextlib.suppress(OSError):
            tmp.chmod(0o600)
        tmp.replace(path)  # atomic, so a reader never sees a half-written record

    # -- reading -----------------------------------------------------------

    def get(self, prefix: str) -> TokenRecord | None:
        path = self._path(prefix)
        if not path.is_file():
            return None
        try:
            return TokenRecord.from_json(json.loads(path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, KeyError, ValueError):
            log.warning("token record %s is unreadable", prefix)
            return None

    def list(self, owner: str | None = None) -> list[TokenRecord]:
        out: list[TokenRecord] = []
        for path in sorted(self.root.glob("*.json")):
            record = self.get(path.stem)
            if record is None:
                continue
            if owner is not None and record.owner != owner:
                continue
            out.append(record)
        out.sort(key=lambda r: r.created_at, reverse=True)
        return out

    # -- verifying ---------------------------------------------------------

    def verify(self, presented: str) -> TokenRecord:
        """Resolve a bearer string to its record, or raise :class:`TokenError`.

        Every failure says the same thing. Distinguishing "no such token" from
        "wrong secret" would let someone enumerate which prefixes exist.
        """
        match = _TOKEN_RE.match((presented or "").strip())
        if not match:
            raise TokenError("That is not a valid API token.")
        prefix, secret = match.group(1), match.group(2)

        record = self.get(prefix)
        if record is None or not hmac.compare_digest(record.hash, _hash_secret(secret)):
            raise TokenError("That API token is not valid.")
        if record.revoked:
            raise TokenError("That API token has been revoked.")
        if record.expired:
            raise TokenError("That API token has expired. Create a new one.")

        self._touch(record)
        return record

    def _touch(self, record: TokenRecord) -> None:
        """Record use, at coarse granularity so this stays off the hot path."""
        now = time.time()
        if record.last_used_at and now - record.last_used_at < LAST_USED_GRANULARITY:
            return
        with self._lock:
            record.last_used_at = now
            with contextlib.suppress(OSError):
                self._write(record)

    # -- revoking ----------------------------------------------------------

    def revoke(self, prefix: str) -> TokenRecord | None:
        """Mark a token dead. The record is kept so the audit trail survives."""
        record = self.get(prefix)
        if record is None:
            return None
        record.revoked = True
        self._write(record)
        log.info("revoked token %s (owner %s)", prefix, record.owner)
        return record

    def delete(self, prefix: str) -> bool:
        path = self._path(prefix)
        if not path.is_file():
            return False
        path.unlink()
        return True
