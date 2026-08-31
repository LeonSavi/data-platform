select
    trade_date,
    venue,
    coalesce(asset_class, 'UNKNOWN')          as asset_class,
    count(*)                                  as trade_count,
    count(*) filter (where side = 'BUY')      as buys,
    count(*) filter (where side = 'SELL')     as sells,
    round(sum(notional), 2)                   as notional,
    round(avg(price), 4)                      as avg_price,
    min(executed_at)                          as first_trade_at,
    max(executed_at)                          as last_trade_at
from {{ ref('int_trades_enriched') }}
group by 1, 2, 3
order by trade_date, venue, asset_class
