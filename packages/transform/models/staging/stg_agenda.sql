-- Type-cast and rename. No business logic here by design: staging stays 1:1
-- with the source so a diff against bronze is always meaningful.
--
-- Blank cells arrive as empty strings rather than NULL, because the parser
-- keeps whatever the workbook held. nullif() is the one liberty taken here.
select
    event_id,
    sheet_name,
    row_number::integer                     as row_number,
    nullif(trim(scope), '')                 as scope,
    upper(nullif(trim(category), ''))        as category,
    nullif(trim(company), '')               as company,
    nullif(trim(isin), '')                  as isin,
    nullif(trim(event_type), '')            as event_type,
    nullif(trim(details), '')               as details,
    nullif(trim(products), '')              as products_raw,
    nullif(trim(task), '')                  as task,
    nullif(trim(comments), '')              as comments,
    nullif(trim(on_hold), '')               as on_hold_note,
    nullif(trim(stage_1), '')               as stage_1_note,
    nullif(trim(stage_2), '')               as stage_2_note,
    nullif(trim(stage_3), '')               as stage_3_note,

    nullif(trim("date"), '')                as due_raw,
    due_kind,
    due_earliest::date                      as due_earliest,
    due_latest::date                        as due_latest,
    due_uncertain,

    nullif(trim(effective_date), '')        as effective_raw,
    effective_kind,
    effective_earliest::date                as effective_earliest,
    effective_latest::date                  as effective_latest,
    effective_uncertain,

    products_kind,
    status,
    nullif(error, '')                       as error
from {{ source('bronze', 'agenda') }}
