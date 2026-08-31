-- The NAV mails are semi-structured: a subject line and a body of key/value
-- pairs. Pulling the numbers out here is the "unstructured -> SQL" step.
select
    message_id,
    subject,
    sender,
    sent_at,
    status,
    source_path,
    try_cast(
        regexp_extract(body, 'NAV per unit:\s*([0-9.]+)', 1) as decimal(18, 4)
    ) as nav_per_unit,
    try_cast(
        replace(regexp_extract(body, 'Total net assets:\s*([0-9,]+)', 1), ',', '')
        as bigint
    ) as total_net_assets,
    try_cast(
        replace(regexp_extract(body, 'Units in issue:\s*([0-9,]+)', 1), ',', '')
        as bigint
    ) as units_in_issue,
    try_cast(regexp_extract(subject, '(\d{4}-\d{2}-\d{2})', 1) as date) as nav_date
from {{ source('bronze', 'emails') }}
