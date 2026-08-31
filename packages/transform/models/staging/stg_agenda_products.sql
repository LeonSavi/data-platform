-- The Products column, one row per code. Left of the pipe in the source cell
-- are instrument types, right of it are index codes; a cell with no pipe is
-- all index codes.
select
    event_id,
    sheet_name,
    row_number::integer as row_number,
    token,
    token_kind,
    position::integer   as position
from {{ source('bronze', 'agenda_products') }}
