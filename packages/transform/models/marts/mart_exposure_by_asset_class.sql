select
    as_of_date,
    coalesce(asset_class, 'UNKNOWN') as asset_class,
    domicile,
    count(*)                              as position_count,
    sum(units)                            as total_units,
    round(sum(market_value), 2)           as market_value,
    count(*) filter (where is_restricted) as restricted_positions,
    count(*) filter (where is_unvalued)   as unvalued_positions
from {{ ref('int_positions_enriched') }}
group by 1, 2, 3
order by market_value desc nulls last
