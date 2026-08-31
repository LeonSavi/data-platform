select
    isin,
    units::bigint       as units,
    market_value,       -- nullable on purpose; ~6% of rows have no valuation
    as_of               as as_of_date
from {{ source('bronze', 'positions') }}
