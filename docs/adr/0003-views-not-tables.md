# ADR-0003: The division saves views, not tables

- **Status:** Accepted
- **Date:** 2026-08-27

## Context

The console is used by a whole division, most of whom are not on the backend team. They need
somewhere to save their work, or they will keep it in a text file on their desktop and paste it
in every morning.

The obvious mechanism — let them create tables — reintroduces the exact problem the whole
project is arranged to avoid.

## Decision

Users may save **views** into **allocated schemas**. They may not create tables.

Everyone gets a private schema derived from their SSO username, plus the shared schemas the
backend team allocates in `DP_SHARED_VIEW_SCHEMAS`.

Critically, **`/api/query` did not gain the ability to write.** Saving a view is a *separate*
endpoint whose payload is validated by the same `check_query` guard and then *stored as text* —
the user never issues DDL. The console's guard is exactly as tight as it was before view
workspaces existed.

Views are stored one `.sql` file per view, so definitions are greppable, diffable and reviewable
in a merge request, and can be promoted into the dbt project by rewriting table references into
`source()` and `ref()` calls.

## Consequences

|  | View | Table |
| --- | --- | --- |
| Copies data | no | yes |
| Costs storage | no | yes |
| Can go stale | no | yes |
| **Creates a new place company data lives** | **no** | **yes** |

That last row is the whole argument. A view is stored SQL, so the answer to "where is this data?"
stays "in the source, exactly once".

- Views are registered into the catalog on every rebuild, so saving one triggers a refresh. That
  made rescan latency a hot path, which is why [ADR-0011](0011-generation-numbered-catalog-files.md)
  matters more than it looks.
- A view whose underlying table disappears is reported against that view and skipped — one broken
  definition cannot take the catalog down for everyone.
- Ownership rules are needed: owner-only delete, plus `DP_ADMIN_USERS`.

## Alternatives rejected

**Let users create tables in a sandbox schema.** Simpler to implement and much worse: every
sandbox table is a copy of company data with no lifecycle, no owner after they leave, and no
governance story.

**Materialised views.** Same objection as tables, wearing a hat.

**Nothing — let them keep their SQL locally.** What happens today. It is why nothing is shared,
reviewed or reusable.
