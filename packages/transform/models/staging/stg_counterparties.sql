select
    counterparty_id,
    legal_name,
    primary_mic         as venue,
    rating
from {{ source('bronze', 'counterparties') }}
