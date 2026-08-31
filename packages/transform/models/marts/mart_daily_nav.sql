-- Joins the unstructured side (NAV mails) to the tabular side (traded notional
-- that day). This is the model that shows the whole point of the pipeline:
-- an email and a Parquet file ending up in one row.
with nav as (
    select nav_date, nav_per_unit, total_net_assets, units_in_issue, status
    from {{ ref('stg_emails') }}
    where nav_date is not null
),

traded as (
    select trade_date, sum(notional) as traded_notional, count(*) as trade_count
    from {{ ref('stg_trades') }}
    group by 1
)

select
    nav.nav_date,
    nav.nav_per_unit,
    nav.total_net_assets,
    nav.units_in_issue,
    traded.trade_count,
    round(traded.traded_notional, 2) as traded_notional,
    round(traded.traded_notional / nullif(nav.total_net_assets, 0) * 100, 4)
        as turnover_pct,
    nav.status
from nav
left join traded on traded.trade_date = nav.nav_date
order by nav.nav_date
