# Where this stands, and what happens next

Status verified against the tree, not from memory. `just check-docs` fails if the claims
below stop matching it; counts are `.py` files unless stated.

## Built

| Package | Files | What works |
| --- | --- | --- |
| `packages/core` | 7 | Settings, `SourceFS`, work paths, synthetic seed, `dp` CLI |
| `packages/hub` | 14 + the console | Catalog over 3 roots, SQL guard, 7 export formats, views, API tokens, typed contract, shared JS client, console |
| `packages/pipelines` | 8 | 6 extract assets, the agenda parser, polling sensor, dbt assets with joined lineage |
| `packages/transform` | 22 | 7 staging → 3 intermediate → 5 marts, 49 dbt tests |
| `packages/client` | 6 | `Hub`, pandas/polars/arrow/duckdb, `dphub` CLI, contract tests |

**267 tests passing.** `just pipeline` runs end to end: PASS=64, ERROR=0.

The **operational agenda** is the first workload modelled from the division's real work rather
than from synthetic finance data: the workbook is read positionally across every sheet, its
`TBA` / `3Q25` / `4Q25-1Q26` dates resolve into windows, and its Products cells explode into a
bridge so *"everything touching this index in the next 30 days"* is one query. See
[ADR-0012](adr/0012-obligations-as-data.md).

## Not built

| | Status |
| --- | --- |
| `frontend/` | **empty** — the vanilla-JS console serves today and now consumes the shared typed client |
| `infra/` | **empty** — no compose, no systemd, no Caddyfile |
| Token page in the console | absent — tokens can only be created via the API |
| Incidents (`dp_core/incidents.py`) | absent |
| AI console + agent bridge | absent |
| Client published to GitLab | not done — name not chosen or registered |
| ESG provider delivery tracker | not built — the second feed into `mart_agenda_calendar`'s shape |

None of these are oversights. They are sequenced behind the milestone below.

---

## Next: prove it internally

> *"Adapt to what we have internally. Run it locally on my company device first — if my team
> approves, we work toward the VPS."*

Everything above is deferred behind this. Building infrastructure before the team has said yes is
building something that might be thrown away.

### 1. Run it locally on the company device ← **current**

Point it at the real share, adapt the extractors to real file shapes, prove nothing was written.
The operational guide is [`WORK-LAPTOP.md`](WORK-LAPTOP.md). This is the only thing that matters
right now.

### 2. Show the team

On a laptop, with their own data, no VPS involved. What to demonstrate is in `WORK-LAPTOP.md` —
the short version is: a query they recognise the answer to, the guard refusing a write, an
`.xlsx` that opens in Excel, and the hash-before/hash-after proof that the share is untouched.

The proof is the part that gets you a yes. The grid is what makes them want one.

### 3. If approved → the VPS

`infra/`: docker-compose, Caddy with SSO forward-auth and TLS, systemd units with
`ReadOnlyPaths=` so layer 2 of [ADR-0002](adr/0002-read-only-source-five-layers.md) becomes
structural, and `DP_REQUIRE_RO_MOUNT=true`.

### 4. Then, in whatever order the team's reaction suggests

- **Token page in the console** — small, and it unblocks everything else. Nobody can use the
  Python client today without someone `curl`-ing a token for them.
- **Publish the client** — pick an org-namespaced name, register it on public PyPI as a stub
  (see [ADR-0008](adr/0008-public-repo-internal-package.md)), set up the group deploy token.
  Small chunk, real value, needs no frontend.
- **Frontend** — Vite + React, virtualised grid, CodeMirror SQL editor. The largest remaining
  chunk and the most visible. Now unblocked: the contract is typed and committed, and
  `static/api.js` is the client to build on. Two things to decide first — `StaticFiles`
  has no SPA fallback, so a deep route 404s; and there is no CORS middleware, so the dev
  server must proxy rather than call across origins.
- **Incidents** — failure bundles a coding agent can act on.
- **AI console** — the verb set from [ADR-0010](adr/0010-command-console-not-shell.md), plus
  exposing the hub as an MCP server so Hermes gets typed tools rather than pasted text.
- **ESG provider delivery tracker** — the second half of
  [ADR-0012](adr/0012-obligations-as-data.md): a provider calendar (on the work branch, since it
  names providers and internal hosts), an asset that expands it into what is expected this cycle,
  another that lists what actually arrived, and an asset check that fails when something overdue
  is still missing. Needs a Dagster schedule — absence cannot be event-driven.

## Open questions

Recorded so they are not rediscovered.

1. **The client's distribution name.** Needs an org prefix and a PyPI stub registration before
   the first publish. `dp-client` is already taken by someone else.
2. **Service accounts.** 90-day tokens suit people. A nightly job that outlives them wants a
   named service account with a longer expiry — decide before someone works around it by sharing
   a personal token.
3. **Where company-specific dbt models live.** The work-branch pattern is written down in
   `AGENTS.md`, but has not been exercised yet. It gets tested for real during step 1.
4. **`.pst` support.** Only if the real exports turn out to be `.pst` rather than `.msg`/`.eml`.
   Heavy dependency; skip until proven necessary.
5. **Agenda change history.** Bronze is flat overwrite, so each run replaces the previous
   landing and *"this event appeared yesterday"* / *"the effective date moved"* cannot be
   answered. A spreadsheet has no history of its own, so this is real value — it needs an
   accumulating write path rather than `Warehouse.bronze_path`.
6. **Does the agenda encode meaning in cell colour?** `python-calamine` reads values only. If a
   fill colour carries status, that is invisible and something else has to carry it. Check on the
   work laptop before relying on the parse.
