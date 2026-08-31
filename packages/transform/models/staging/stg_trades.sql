-- Type-cast and rename. No business logic here by design: staging stays 1:1
-- with the source so a diff against bronze is always meaningful.
select
    trade_id,
    dt                          as trade_date,
    mic                         as venue,
    isin,
    upper(side)                 as side,
    quantity::bigint            as quantity,
    price::decimal(18, 4)       as price,
    currency,
    executed_at,
    (quantity * price)::decimal(24, 4) as notional
from {{ source('bronze', 'trades') }}
