select
    t.trade_id,
    t.trade_date,
    t.venue,
    t.isin,
    t.side,
    t.quantity,
    t.price,
    t.notional,
    t.currency,
    t.executed_at,
    i.asset_class,
    i.domicile,
    i.is_restricted
from {{ ref('stg_trades') }} t
left join {{ ref('stg_instruments') }} i using (isin)
