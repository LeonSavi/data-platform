-- The obligations shape: one row per thing that is due, and whether it
-- happened. The provider-delivery feed lands in the same columns later, which
-- is why `source` exists on a table that currently has one.
--
-- `status` and `days_until_due` are computed at build time and frozen into the
-- Parquet, so they are as-of `built_at` and not as-of when you read them. The
-- window columns are there so a view can recompute either from scratch.
select
    event_id                            as obligation_id,
    'agenda'                            as source,
    sheet_name,
    coalesce(company, details, task)    as subject,
    details,
    task,
    scope,
    category,
    event_type,
    isin,

    window_start                        as due_earliest,
    window_end                          as due_latest,
    window_kind                         as due_kind,
    window_uncertain                    as due_uncertain,
    is_scheduled,
    date_diff('day', current_date, window_end) as days_until_due,

    status_derived                      as status,
    stages_complete,
    on_hold_note,
    stage_1_note,
    stage_2_note,
    stage_3_note,
    comments,

    products_raw,
    products_kind,
    status                              as parse_status,
    error                               as parse_error,
    current_date                        as built_at
from {{ ref('int_agenda_resolved') }}
order by window_start nulls last, sheet_name, row_number
