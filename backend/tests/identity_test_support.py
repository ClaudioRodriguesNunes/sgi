from __future__ import annotations

import psycopg

from backend.app.domain.accounts import UserAccount


def seed_confirmed_student_identity(dsn: str, account: UserAccount) -> None:
    """Provision a confirmed ALUNO identity for legacy-style test accounts.

    These fixtures use LocalIdentityService without the registration workflow.
    After the durable identity cutover, such accounts need the same explicit
    identity state that the application reads during authentication.
    """
    with psycopg.connect(dsn) as connection:
        connection.execute(
            """
            INSERT INTO sgi_account_identity_states (
                user_id,email_normalized,confirmation_state,identity_version,
                is_legacy,confirmed_at,created_at,updated_at
            ) VALUES (%s,%s,'CONFIRMADO',1,FALSE,NOW(),NOW(),NOW())
            ON CONFLICT (user_id) DO UPDATE SET
                email_normalized=EXCLUDED.email_normalized,
                confirmation_state='CONFIRMADO',
                is_legacy=FALSE,
                activation_environment_id=NULL,
                confirmed_at=NOW(),
                updated_at=NOW()
            """,
            (account.user_id, account.email),
        )
        connection.commit()


def retain_active_capabilities(
    dsn: str,
    account: UserAccount,
    capabilities: tuple[str, ...] = (),
) -> None:
    """Make a test account's active capability set explicit.

    LocalIdentityService always applies profile defaults.  Tests that model a
    reduced capability set must revoke the omitted defaults after creation,
    without changing the production defaults.
    """
    with psycopg.connect(dsn) as connection:
        connection.execute(
            """
            UPDATE sgi_user_capability_grants
            SET active = FALSE, revoked_at = NOW(), updated_at = NOW()
            WHERE user_id = %s
              AND active = TRUE
              AND NOT (capability = ANY(%s))
            """,
            (account.user_id, list(capabilities)),
        )
        connection.commit()
