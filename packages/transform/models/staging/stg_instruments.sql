select
    isin,
    name                as instrument_name,
    asset_class,
    domicile,
    is_restricted::boolean as is_restricted
from {{ source('bronze', 'instruments') }}
