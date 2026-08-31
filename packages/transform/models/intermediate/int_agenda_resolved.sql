-- Where the agenda becomes answerable.
--
-- Two date columns, and which one governs depends on the sheet: the corporate
-- action sheet leaves the first as "TBA" and carries the timing in the second,
-- while the calendar sheets fill both. So the operative window comes from the
-- first column when it resolved to anything, and the second otherwise.
--
-- Status is derived, never stored. The workbook stays the system of record -
-- see ADR-0012.
with resolved as (
    select
        *,
        coalesce(due_earliest, effective_earliest) as window_start,
        coalesce(due_latest, effective_latest)     as window_end,
        case
            when due_earliest is not null then due_kind
            else effective_kind
        end                                        as window_kind,
        case
            when due_earliest is not null then due_uncertain
            else effective_uncertain
        end                                        as window_uncertain
    from {{ ref('stg_agenda') }}
)

select
    *,
    (window_start is not null)                     as is_scheduled,
    (stage_3_note is not null)                       as is_complete,
    case
        when on_hold_note is not null then 'suspended'
        when stage_3_note is not null     then 'done'
        when window_end is null         then 'unscheduled'
        when window_end < current_date  then 'overdue'
        else 'open'
    end                                            as status_derived,
    -- How far through the three-stage completion sequence this row is.
    (stage_1_note is not null)::int
        + (stage_2_note is not null)::int
        + (stage_3_note is not null)::int            as stages_complete
from resolved
