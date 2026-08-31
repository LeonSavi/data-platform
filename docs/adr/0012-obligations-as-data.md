# ADR-0012: The operational calendar is data, not orchestration

- **Status:** Accepted
- **Date:** 2026-08-31

## Context

Two of the division's real workloads arrived at once, and they are the same shape:

- **The agenda workbook.** A corporate-action pipeline sheet plus a rolling monthly task
  calendar. Rows say *what has to happen and roughly when*.
- **The ESG data-provider cycle.** ~15 providers, each with a cadence and a week-relative
  schedule: send a universe in W1, receive a file in W2, build a review file in W3.

Both ask *"is this thing due, and did it happen?"* — which is a different question from
everything else this platform does. The rest of the pipeline is *data arrived, transform it*. Here
the answer that matters most is an **absence**: a provider file that should exist and does not.
Nothing in the platform could see an absence. The polling sensor
([ADR-0004](0004-polling-not-inotify.md)) only ever fires on files that *did* show up.

The obvious way to model the provider cycle is one Dagster `ScheduleDefinition` per provider
step. That is roughly forty schedules. It also puts the division's operating calendar inside
Python, where *"what is due next week?"* cannot be answered with a query, only by reading code.

## Decision

**The calendar is data. Dagster orchestrates over it; it does not contain it.**

- Obligations are rows in a mart — one per thing that is due, with a date *window*, a status, and
  where it came from. `mart_agenda_calendar` is the first feed; the provider tracker lands in the
  same columns.
- Dagster's job is to materialise the two sides — what is expected, what was observed — and to
  run the check that compares them. Three assets and one schedule, not forty schedules.
- **Status is derived, never stored.** The workbook stays the system of record. The platform
  reads the completion columns the operators already fill in and computes `done` / `open` /
  `overdue` / `suspended` / `unscheduled` from them. It never owns task state.
- Dates are resolved into `(earliest, latest, kind, uncertain)` at ingest, because the real
  columns hold `TBA`, `2025`, `3Q25`, `4Q25-1Q26` and `Oct 2025?` alongside real dates. A window
  lets a quarter and an exact day be compared by the same SQL.
- **A shifted header fails the asset.** Every sheet after the first is headerless and read
  positionally, so an inserted column shifts every value silently. There is no safe degraded
  mode, so this is the one thing that is not quarantined.

## Consequences

- *"What is due next week?"* and *"everything touching this index in the next 30 days"* are
  queries, against a mart, through the same console and the same pip client as everything else.
  No new surface.
- Adding a provider is a row in a config file, not a code change and not a deployment.
- The alarm for a late file is a Dagster **asset check** — visible in a UI that is already
  running, with no notification code anywhere in the repo. It is a pull, not a push: nobody is
  emailed. That is a real limitation and a deliberate one for now.
- Two Dagster concepts arrive that the repo had never used: asset checks, and (for phase 2) a
  schedule. Time-based evaluation is unavoidable — absence cannot be event-driven.
- Statuses computed at build time are frozen into the Parquet, so they are as-of `built_at`
  rather than as-of read time. The window columns are exposed so a view can recompute.
- The agenda is a *mutable* spreadsheet and Dagster's model is immutable materialisations, so
  each run overwrites the previous landing. Change history — *"this event appeared yesterday",
  "the effective date moved"* — is not captured yet, and a spreadsheet has none of its own.

## Alternatives rejected

**One Dagster schedule per provider step.** ~40 schedules, unqueryable, and the operating
calendar ends up trapped in Python. Rejected above.

**Let the platform own completion state.** A tick-box in the UI writing to a store under
`DP_WORK_ROOT`. Better UX, but it immediately competes with the workbook as the source of truth
and someone will update one and not the other. Excel wins that fight; read it instead.

**Write status back to the workbook.** Violates the rule the whole project is built around
([ADR-0002](0002-read-only-source-five-layers.md)), and the workbook lives on the share.

**Parse the provider documentation at runtime.** The cycle is currently written as prose. Parsing
prose on every run makes a formatting edit a production incident. Convert it once into a
structured file and version that.

**Send email or SFTP when something is late or due.** Makes the platform capable of pushing
company data outward, which is a materially different risk posture from anything it does today.
Generated files land in an outbox and a person sends them.

**Quarantine a shifted header like a bad row.** The quarantine contract exists for rows, where
the other rows are still correct. A shifted header makes *every* row wrong, so carrying on is
never the right answer.
