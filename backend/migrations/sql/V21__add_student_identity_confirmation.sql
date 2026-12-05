-- OV2-10-A: authoritative student e-mail confirmation and legacy cutover.
-- This migration creates structure only. It deliberately does not start T0.

CREATE TABLE sgi_identity_activations (
    environment_id TEXT PRIMARY KEY,
    release_identity TEXT NOT NULL,
    t0_legacy TIMESTAMPTZ NOT NULL,
    legacy_ends_at TIMESTAMPTZ NOT NULL,
    state TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_identity_activations_window_check
        CHECK (legacy_ends_at = t0_legacy + INTERVAL '24 hours'),
    CONSTRAINT sgi_identity_activations_state_check
        CHECK (state IN ('ACTIVE', 'RECONCILIATION_REQUIRED'))
);

CREATE TABLE sgi_account_identity_states (
    user_id TEXT PRIMARY KEY REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    email_normalized TEXT NOT NULL,
    confirmation_state TEXT NOT NULL,
    identity_version BIGINT NOT NULL DEFAULT 1,
    is_legacy BOOLEAN NOT NULL DEFAULT FALSE,
    activation_environment_id TEXT REFERENCES sgi_identity_activations(environment_id),
    confirmed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_account_identity_states_state_check
        CHECK (confirmation_state IN ('DESCONHECIDO', 'PENDENTE', 'CONFIRMADO')),
    CONSTRAINT sgi_account_identity_states_version_check CHECK (identity_version >= 1),
    CONSTRAINT sgi_account_identity_states_email_lower_check
        CHECK (email_normalized = LOWER(BTRIM(email_normalized))),
    CONSTRAINT sgi_account_identity_states_confirmed_check CHECK (
        (confirmation_state = 'CONFIRMADO' AND confirmed_at IS NOT NULL)
        OR (confirmation_state <> 'CONFIRMADO' AND confirmed_at IS NULL)
    ),
    CONSTRAINT sgi_account_identity_states_legacy_check CHECK (
        (is_legacy AND activation_environment_id IS NOT NULL)
        OR (NOT is_legacy)
    )
);

CREATE UNIQUE INDEX sgi_account_identity_states_email_unique_idx
ON sgi_account_identity_states (LOWER(email_normalized));

CREATE TABLE sgi_identity_challenges (
    challenge_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES sgi_user_accounts(user_id) ON DELETE RESTRICT,
    email_normalized TEXT NOT NULL,
    context TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    invalid_attempts INTEGER NOT NULL DEFAULT 0,
    issued_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    invalidated_at TIMESTAMPTZ,
    CONSTRAINT sgi_identity_challenges_context_check
        CHECK (context IN ('REGISTRATION', 'RESEND', 'RECOVERY')),
    CONSTRAINT sgi_identity_challenges_status_check CHECK (status IN (
        'PENDENTE', 'CONSUMIDO', 'EXPIRADO', 'INVALIDADO', 'BLOQUEADO_POR_TENTATIVAS'
    )),
    CONSTRAINT sgi_identity_challenges_attempts_check
        CHECK (invalid_attempts BETWEEN 0 AND 5),
    CONSTRAINT sgi_identity_challenges_expiry_check
        CHECK (expires_at = issued_at + INTERVAL '24 hours')
);

CREATE UNIQUE INDEX sgi_identity_challenges_one_pending_per_user_idx
ON sgi_identity_challenges (user_id) WHERE status = 'PENDENTE';
CREATE INDEX sgi_identity_challenges_user_issued_idx
ON sgi_identity_challenges (user_id, issued_at DESC);

CREATE TABLE sgi_identity_origin_events (
    event_id TEXT PRIMARY KEY,
    origin_hash TEXT NOT NULL,
    event_scope TEXT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_identity_origin_events_scope_check
        CHECK (event_scope IN ('CONFIRMATION', 'PUBLIC_REQUEST'))
);
CREATE INDEX sgi_identity_origin_events_window_idx
ON sgi_identity_origin_events (origin_hash, event_scope, occurred_at DESC);

CREATE TABLE sgi_identity_delivery_tasks (
    task_id TEXT PRIMARY KEY,
    challenge_id TEXT NOT NULL UNIQUE REFERENCES sgi_identity_challenges(challenge_id) ON DELETE RESTRICT,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ NOT NULL,
    reconcile_after TIMESTAMPTZ NOT NULL,
    last_error_code TEXT,
    claim_token TEXT,
    claimed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT sgi_identity_delivery_tasks_status_check
        CHECK (status IN ('PENDENTE','RETRY','PROCESSANDO','ENTREGUE','FALHA_FINAL','RECONCILIAR')),
    CONSTRAINT sgi_identity_delivery_tasks_attempts_check CHECK (attempts BETWEEN 0 AND 3),
    CONSTRAINT sgi_identity_delivery_tasks_reconcile_check
        CHECK (reconcile_after = created_at + INTERVAL '15 minutes'),
    CONSTRAINT sgi_identity_delivery_tasks_claim_check CHECK (
        (status='PROCESSANDO' AND claim_token IS NOT NULL AND claimed_at IS NOT NULL)
        OR (status<>'PROCESSANDO' AND claim_token IS NULL AND claimed_at IS NULL)
    )
);
CREATE INDEX sgi_identity_delivery_tasks_due_idx
ON sgi_identity_delivery_tasks (next_attempt_at) WHERE status IN ('PENDENTE','RETRY');

CREATE OR REPLACE FUNCTION sgi_reject_user_email_update()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF LOWER(BTRIM(NEW.email)) IS DISTINCT FROM LOWER(BTRIM(OLD.email)) THEN
        RAISE EXCEPTION 'account e-mail is immutable' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER sgi_user_accounts_email_immutable_trigger
BEFORE UPDATE OF email ON sgi_user_accounts
FOR EACH ROW EXECUTE FUNCTION sgi_reject_user_email_update();
