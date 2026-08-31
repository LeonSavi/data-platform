"""Who is asking.

Two ways in, and they resolve to the same :class:`User`:

**A browser**, authenticated by a reverse proxy doing SSO, which passes the
username on a header. The hub never sees a password.

The one thing that matters here: **the header is only trustworthy if the proxy
strips it from inbound requests.** If this process is reachable directly, a
client can set ``X-Forwarded-User: whoever`` and become them. So trusting the
header is opt-in (``DP_TRUST_USER_HEADER=true``), and until it is turned on
everyone is the same anonymous user with no private workspace.

**A script**, holding an API token (see :mod:`dp_hub.tokens`), which cannot
produce that header and should not be able to. A token resolves to its owner
with their schemas and their ownership rules - but only the scopes it was
granted, which default to read-only.

``User.via`` records which route was used, and one decision hangs off it:
minting a token requires an interactive session, so a token can never widen its
own scope or extend its own life.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from fastapi import Request

from dp_core.settings import Settings
from dp_hub.sqlguard import slug
from dp_hub.tokens import READ, WRITE, TokenError, TokenStore

__all__ = ["AuthRequired", "ScopeRequired", "User", "resolve_user", "user_schema"]


class AuthRequired(Exception):
    """A presented credential was rejected or missing. Surfaces as 401."""


class ScopeRequired(Exception):
    """The caller is known but lacks the scope for this action. Surfaces as 403."""


# Usernames arrive from an SSO proxy and can be anything - an email, a DOMAIN\user,
# a UPN. Keep only what makes a sane schema name.
_SAFE = re.compile(r"[^0-9a-zA-Z_.@\\-]")


def user_schema(username: str) -> str:
    """The private workspace schema for *username*.

    ``leonardo.saviane@example.com`` -> ``user_leonardo_saviane_example_com``
    """
    return slug(f"user_{username}")


@dataclass(frozen=True)
class User:
    name: str
    is_anonymous: bool
    is_admin: bool
    private_schema: str | None
    shared_schemas: tuple[str, ...]
    # "proxy" - an SSO browser session. "token" - an API token. "anonymous" -
    # neither. Only a proxy session may mint a token.
    via: str = "anonymous"
    scopes: frozenset[str] = frozenset({READ, WRITE})
    token_prefix: str | None = None

    @property
    def writable_schemas(self) -> tuple[str, ...]:
        """Everywhere this user may create a view, if their scopes allow it."""
        if WRITE not in self.scopes:
            return ()
        private = (self.private_schema,) if self.private_schema else ()
        return private + self.shared_schemas

    @property
    def allocated_schemas(self) -> tuple[str, ...]:
        """Where this user *would* be able to write with a write-scoped credential.

        Kept separate from ``writable_schemas`` so a read-only token can still
        be told what it is missing rather than just "you have nowhere to write".
        """
        private = (self.private_schema,) if self.private_schema else ()
        return private + self.shared_schemas

    @property
    def may_write_anywhere(self) -> bool:
        return WRITE in self.scopes

    def may_write(self, schema: str) -> bool:
        return schema.lower() in {s.lower() for s in self.writable_schemas}

    def may_delete(self, owner: str) -> bool:
        """Owners manage their own views; admins can clean up anyone's."""
        if WRITE not in self.scopes:
            return False
        return self.is_admin or (owner == self.name and not self.is_anonymous)

    def may_issue_tokens(self) -> bool:
        """Only an interactive session. A token must never mint another token,
        or a leaked read-only credential could quietly upgrade itself."""
        return self.via == "proxy" and not self.is_anonymous

    def as_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "anonymous": self.is_anonymous,
            "admin": self.is_admin,
            "via": self.via,
            "scopes": sorted(self.scopes),
            "token_prefix": self.token_prefix,
            "private_schema": self.private_schema,
            "shared_schemas": list(self.shared_schemas),
            "writable_schemas": list(self.writable_schemas),
            "allocated_schemas": list(self.allocated_schemas),
            "may_issue_tokens": self.may_issue_tokens(),
        }


def _anonymous(settings: Settings, shared: tuple[str, ...]) -> User:
    """No identity available: shared schemas only, and no claim to ownership."""
    return User(
        name=settings.anonymous_user,
        is_anonymous=True,
        is_admin=False,
        private_schema=None,
        shared_schemas=shared,
        via="anonymous",
        # An anonymous browser session can still save into a shared space, the
        # way it could before tokens existed.
        scopes=frozenset({READ, WRITE}),
    )


def _from_token(
    presented: str, settings: Settings, tokens: TokenStore, shared: tuple[str, ...]
) -> User:
    try:
        record = tokens.verify(presented)
    except TokenError as exc:
        raise AuthRequired(str(exc)) from None

    name = _SAFE.sub("", record.owner)[:128]
    if not name:
        raise AuthRequired("That API token has no usable owner.")

    return User(
        name=name,
        is_anonymous=False,
        is_admin=name in settings.admins,
        private_schema=user_schema(name),
        shared_schemas=shared,
        via="token",
        scopes=frozenset(record.scopes),
        token_prefix=record.prefix,
    )


def resolve_user(request: Request, settings: Settings, tokens: TokenStore | None = None) -> User:
    """Identify the caller.

    A bearer token wins over the proxy header. That ordering matters: if the
    hub sits behind the SSO proxy, the proxy sets the header on *every* request
    including API calls, so a token holder would otherwise silently inherit
    whatever browser session happened to be attached.
    """
    shared = tuple(settings.shared_schemas)

    header = (request.headers.get("Authorization") or "").strip()
    scheme, _, presented = header.partition(" ")
    if scheme.lower() == "bearer":
        # An empty or malformed bearer value is a failed credential, not an
        # absent one. Falling through to anonymous here would silently downgrade
        # a client that meant to authenticate and got its token wrong.
        if tokens is None:
            raise AuthRequired("API tokens are not enabled on this server.")
        return _from_token(presented.strip(), settings, tokens, shared)

    if not settings.trust_user_header:
        return _anonymous(settings, shared)

    raw = (request.headers.get(settings.user_header) or "").strip()
    if not raw:
        return _anonymous(settings, shared)

    name = _SAFE.sub("", raw)[:128]
    if not name:
        return _anonymous(settings, shared)

    return User(
        name=name,
        is_anonymous=False,
        is_admin=name in settings.admins,
        private_schema=user_schema(name),
        shared_schemas=shared,
        via="proxy",
        scopes=frozenset({READ, WRITE}),
    )
