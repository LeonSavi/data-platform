# ADR-0010: A command console, not a shell

- **Status:** Accepted
- **Date:** 2026-08-27

## Context

The console should have a terminal-shaped pane where you can talk to an assistant and inspect
what the backend is doing. The obvious implementation is xterm.js over a pty — a real shell in
the browser, which is genuinely useful for operations.

## Context that rules it out

A pty in the browser is remote code execution by design. It bypasses `check_query`, it bypasses
`SourceFS`, and it bypasses the read-only mount if the process has any writable path to the
share. Every guard in [ADR-0002](0002-read-only-source-five-layers.md) becomes decorative the
moment a shell exists next to them.

For a tool that a whole division reaches over a network, pointed at someone else's live data,
that is not a trade worth making.

## Decision

A **command console**: terminal look and feel, fixed verb set, no shell.

| Verb | Does |
| --- | --- |
| `\tables`, `\d <table>` | catalog and schema |
| `\run <sql>` / bare SQL | executes through the same `check_query` guard |
| `\assets`, `\runs`, `\logs <id>` | Dagster status |
| `\incidents`, `\fix <id>` | incident bundle → agent |
| `\explain` | explain the current query or error |
| free text | the model, with session context |

"Mirroring the terminal" means the assistant's context is assembled from what the user can
already see — current SQL, last error, recent console entries, the schema summary. Never row
values.

## Consequences

- The console cannot run an arbitrary command, so the read-only guarantee stays structural rather
  than depending on who is logged in.
- Operational tasks needing a real shell are done over SSH by someone who has it — which is the
  correct set of people anyway.
- A documented, disabled-by-default pty module behind auth and an explicit env flag remains
  possible later, on a box where that is appropriate.

## Alternatives rejected

**Real pty via xterm.js.** Rejected above.

**Chat panel with no verbs.** Simpler, and loses the ability to inspect Dagster or an incident
without leaving the page.
