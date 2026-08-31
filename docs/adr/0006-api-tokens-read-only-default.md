# ADR-0006: API tokens, read-only by default

- **Status:** Accepted
- **Date:** 2026-08-27

## Context

The console gets its identity from an SSO reverse proxy setting `X-Forwarded-User`. A Python
script cannot produce that header — and if it could, the header would be worthless as a
credential, because anyone could set it.

So the pip-installable client needs some other way to prove who it is.

## Decision

Bearer **API tokens** that resolve to exactly the user who created them, with the same private
schema, the same shared schemas and the same ownership rules as their browser session. A token
grants no new capability; it lets an existing one be reached without a browser.

Three properties carry the weight:

1. **Read-only unless `write` is granted at creation.** A leaked token reads what its owner can
   read and changes nothing.
2. **A token cannot mint another token.** `POST /api/tokens` requires `via == "proxy"` — an
   interactive session. Without this, a leaked read-only token could issue itself a write-scoped
   one and the default would be decorative.
3. **The secret is shown once.** Only a SHA-256 digest is stored, so a compromised
   `DP_WORK_ROOT` yields no usable credentials.

A bearer token **wins over** the proxy header. Behind SSO the proxy sets that header on every
request including API calls, so if the header won, a token holder would silently inherit whatever
browser session happened to be attached.

## Consequences

- Scope refusals return **403**, not 400. "Your request was malformed" and "you are not allowed
  to do that" are different problems; a client should not have to grep a message to tell them
  apart.
- Every verification failure returns the *same* message, so nobody can enumerate which token
  prefixes exist.
- `last_used_at` is written at five-minute granularity, not per request — otherwise every query
  puts a file write on the hot path.
- 90-day default expiry means a scheduled job breaks quarterly unless someone thinks about
  service accounts. Noted as an open question rather than solved prematurely.

## Alternatives rejected

**SHA-256 is used deliberately, not lazily.** argon2 and bcrypt exist to slow an attacker down
over a *low-entropy* secret a human chose. This secret is 256 bits straight from the OS CSPRNG —
there is no dictionary to grind and nothing a work factor buys. A plain digest is the correct
primitive and costs no dependency. This is commented in the code because it looks wrong to a
reviewer pattern-matching on "hashing a credential".

**OIDC device code flow.** No long-lived secret on disk and identity stays with the IdP. Needs an
app registration and admin consent, which is usually the blocker. Worth revisiting.

**mTLS.** Strongest, and terminates at the proxy so the hub needs no auth code. Issuing,
distributing and rotating certificates for a whole division is real ongoing work.

**Non-expiring tokens.** Simplest for CI, and the thing auditors object to first.
