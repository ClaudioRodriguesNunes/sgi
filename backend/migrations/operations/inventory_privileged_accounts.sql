-- Read-only, redacted inventory required before the governed OV1-07 cutover.
-- It exposes opaque identifiers and state only; no name, email or credential data.

BEGIN TRANSACTION READ ONLY;

SELECT COUNT(*) AS active_administrator_count
FROM sgi_user_accounts
WHERE profile = 'ADMINISTRADOR'
  AND status = 'ATIVA'
  AND active;

SELECT
    account.user_id,
    EXISTS (
        SELECT 1
        FROM sgi_user_capability_grants AS grant_row
        WHERE grant_row.user_id = account.user_id
          AND grant_row.capability = 'MANAGE_USERS_AND_DELEGATIONS'
          AND grant_row.active
    ) AS has_management_grant
FROM sgi_user_accounts AS account
WHERE account.profile = 'ADMINISTRADOR'
  AND account.status = 'ATIVA'
  AND account.active
ORDER BY account.user_id;

COMMIT;
