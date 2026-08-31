-- One row per (event, index code). This is the join the division actually
-- wants: "everything touching this index in the next 30 days" stops being a
-- manual read of a Products cell and becomes a WHERE clause.
select
    p.token                     as index_code,
    p.token_kind,
    e.event_id,
    e.sheet_name,
    e.company,
    e.isin,
    e.event_type,
    e.details,
    e.window_start              as due_earliest,
    e.window_end                as due_latest,
    e.window_kind               as due_kind,
    e.window_uncertain          as due_uncertain,
    e.status_derived            as status,
    e.task
from {{ ref('stg_agenda_products') }} as p
inner join {{ ref('int_agenda_resolved') }} as e using (event_id)
order by p.token, e.window_start nulls last
