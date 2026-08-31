-- The "combine it with SQL" step: positions carry only an ISIN, so everything
-- you would actually want to group by lives in the instrument reference data.
select
    p.isin,
    p.units,
    p.market_value,
    p.as_of_date,
    i.instrument_name,
    i.asset_class,
    i.domicile,
    i.is_restricted,
    p.market_value is null as is_unvalued
from {{ ref('stg_positions') }} p
left join {{ ref('stg_instruments') }} i using (isin)
