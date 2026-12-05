from __future__ import annotations

from datetime import UTC, datetime, timedelta
from copy import deepcopy
from dataclasses import replace
import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

import backend.app.services.account_reconciliation as reconciliation_service
from backend.app.domain.authorization import Capability, default_capabilities_for_profile
from backend.app.services.account_reconciliation import (
    ReconciliationError,
    apply_plan,
    approve_plan,
    build_dry_run_plan,
    inspect_schema,
    plan_fingerprint,
    rollback_plan,
    validate_isolated_target,
    verify_plan_result,
    write_plan,
)


# Expectativa normativa independente: catálogo fechado de 14 e política 3/7/8
# são exercitados em test_authorization.py. Esta coleção literal mantém a
# reconciliação independente da função de produção sob teste.
EXPECTED_ADMIN_DEFAULT_CAPABILITIES = frozenset(
    {
        "PARAMETERIZE_COURSE_RULES",
        "PUBLISH_COURSE_RULES",
        "MANAGE_COURSES_AND_GRADES",
        "VIEW_OPERATIONAL_REPORTS",
        "VIEW_DASHBOARDS",
        "MANAGE_USERS_AND_DELEGATIONS",
        "VIEW_AUDIT",
        "REPROCESS_TASKS",
    }
)
from backend.app.domain.accounts import UserProfile
from backend.migrations.schema_guard import EXPECTED_SCHEMA_VERSION
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.postgres_support import PostgresTestCluster


class _RecordedCursor:
    def __init__(self, cursor, connection, identity_row=None) -> None:
        self._cursor = cursor
        self._connection = connection
        self._identity_row = identity_row
        self._identity_query = False

    def __enter__(self):
        self._cursor.__enter__()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return self._cursor.__exit__(exc_type, exc_value, traceback)

    def execute(self, query, params=None):
        statement = str(query)
        self._connection.cursor_statements.append(statement)
        self._identity_query = "SELECT current_database()" in statement
        if params is None:
            return self._cursor.execute(query)
        return self._cursor.execute(query, params)

    def fetchone(self):
        if self._identity_query and self._identity_row is not None:
            self._identity_query = False
            return dict(self._identity_row)
        return self._cursor.fetchone()

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class _RecordedConnection:
    def __init__(self, connection, identity_row=None) -> None:
        self._connection = connection
        self._identity_row = identity_row
        self.execute_statements: list[str] = []
        self.cursor_statements: list[str] = []

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return self._connection.__exit__(exc_type, exc_value, traceback)

    def execute(self, query, params=None):
        self.execute_statements.append(str(query))
        if params is None:
            return self._connection.execute(query)
        return self._connection.execute(query, params)

    def cursor(self, *args, **kwargs):
        return _RecordedCursor(
            self._connection.cursor(*args, **kwargs),
            self,
            self._identity_row,
        )

    def __getattr__(self, name):
        return getattr(self._connection, name)


class AccountReconciliationP08Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start_disposable()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute("DELETE FROM sgi_validator_courses WHERE user_id LIKE 'p08-%'")
            connection.execute("DELETE FROM sgi_user_capability_grants WHERE user_id LIKE 'p08-%'")
            connection.execute("DELETE FROM sgi_user_privilege_states WHERE user_id LIKE 'p08-%'")
            connection.execute("DELETE FROM sgi_audit_events WHERE entity_id LIKE 'p08-%' OR detail LIKE '%user_id=p08-%'")
            connection.execute("DELETE FROM sgi_user_accounts WHERE user_id LIKE 'p08-%'")
            connection.execute("DELETE FROM sgi_courses WHERE course_id LIKE 'p08-course-%'")
            connection.commit()
        self.suffix = uuid4().hex

    def _account(
        self,
        profile: UserProfile,
        *,
        active: bool = True,
        status: str = "ATIVA",
        capabilities: tuple[Capability, ...] = (),
        provisioning_event: bool = False,
        historical_baseline: bool = False,
        historical_baseline_capabilities: tuple[Capability, ...] | None = None,
    ) -> str:
        user_id = f"p08-{self.suffix}-{profile.value.lower()}-{uuid4().hex[:8]}"
        now = datetime.now(UTC)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_user_accounts (
                    user_id, name, email, profile, password_hash, status, active,
                    created_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    user_id,
                    "P08 synthetic account",
                    f"{user_id}@example.invalid",
                    profile.value,
                    "synthetic-not-a-secret",
                    status,
                    active,
                    now,
                    now,
                ),
            )
            if profile in {UserProfile.VALIDADOR, UserProfile.ADMINISTRADOR}:
                connection.execute(
                    "INSERT INTO sgi_user_privilege_states (user_id, version, updated_at) VALUES (%s, 1, %s)",
                    (user_id, now),
                )
            for capability in capabilities:
                connection.execute(
                    """
                    INSERT INTO sgi_user_capability_grants
                        (user_id, capability, active, granted_at, revoked_at, updated_at)
                    VALUES (%s, %s, TRUE, %s, NULL, %s)
                    """,
                    (user_id, capability.value, now, now),
                )
            if provisioning_event:
                self._audit(
                    connection,
                    user_id=user_id,
                    action_type="PRIVILEGED_ACCOUNT_PROVISIONED",
                    detail=(
                        f"entity=user_account;user_id={user_id};"
                        f"profile={profile.value};operation=PROVISIONED"
                    ),
            )
            if historical_baseline:
                baseline_capabilities = (
                    historical_baseline_capabilities
                    if historical_baseline_capabilities is not None
                    else self._all_defaults(profile)
                )
                for capability in baseline_capabilities:
                    self._audit(
                        connection,
                        user_id=user_id,
                        action_type="CAPABILITY_HISTORICAL_BASELINE",
                        detail=(
                            "entity=user_privilege;kind=CAPABILITY;"
                            f"user_id={user_id};profile={profile.value};"
                            f"capability={capability.value};historical_state=NEVER_GRANTED;"
                            f"evidence_id=synthetic-baseline-{capability.value.lower()};"
                            "source=P08-C01-synthetic-history"
                        ),
                    )
            connection.commit()
        return user_id

    def _audit(
        self,
        connection: psycopg.Connection,
        *,
        user_id: str,
        action_type: str,
        detail: str,
    ) -> None:
        connection.execute(
            """
            INSERT INTO sgi_audit_events
                (event_id, actor_kind, actor_user_id, occurred_at, action_type, detail,
                 entity_type, entity_id, result)
            VALUES (%s, 'SYSTEM', NULL, clock_timestamp(), %s, %s,
                    'user_privilege', %s, 'SUCCESS')
            """,
            (str(uuid4()), action_type, detail, user_id),
        )

    def _all_defaults(self, profile: UserProfile) -> tuple[Capability, ...]:
        return default_capabilities_for_profile(profile)

    def _approve(self, plan: dict) -> dict:
        return approve_plan(
            plan,
            approved_by="human-reviewer-p08",
            approval_reference="DH-P08-SYNTHETIC-001",
        )

    def _plan(self, **kwargs) -> dict:
        return build_dry_run_plan(
            self.cluster.dsn,
            authorization=self.cluster.authorization,
            **kwargs,
        )

    def _apply(self, plan: dict, **kwargs) -> dict:
        return apply_plan(
            self.cluster.dsn,
            plan,
            authorization=self.cluster.authorization,
            **kwargs,
        )

    def _rollback(self, plan: dict, **kwargs) -> dict:
        return rollback_plan(
            self.cluster.dsn,
            plan,
            authorization=self.cluster.authorization,
            **kwargs,
        )

    def _verify(self, plan: dict, **kwargs) -> dict:
        return verify_plan_result(
            self.cluster.dsn,
            plan,
            authorization=self.cluster.authorization,
            **kwargs,
        )

    def _assert_exact_reconciliation_events(
        self,
        events: list[tuple[str, str]],
        *,
        action_type: str,
        before: str,
        after: str,
        plan: dict,
    ) -> None:
        expected = {
            (
                action_type,
                capability,
                before,
                after,
                plan["plan_id"],
                plan["plan_sha256"][:24],
            )
            for capability in EXPECTED_ADMIN_DEFAULT_CAPABILITIES
        }
        observed: list[tuple[str, str, str, str, str, str]] = []
        for observed_action, detail in events:
            fields = {
                key: value
                for key, value in (
                    item.split("=", 1) for item in detail.split(";") if "=" in item
                )
            }
            observed.append(
                (
                    observed_action,
                    fields.get("capability", ""),
                    fields.get("before", ""),
                    fields.get("after", ""),
                    fields.get("plan_id", ""),
                    fields.get("plan_sha256", ""),
                )
            )
        self.assertEqual(len(events), len(expected))
        self.assertEqual(set(observed), expected)

    def test_t1501_and_t1511_proven_never_granted_is_dry_run_and_applyable(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        before = self._counts(user_id)
        plan = self._plan()
        account = self._plan_account(plan, user_id)
        self.assertEqual(account["classification"], "DEFAULT_NEVER_GRANTED_PROPOSE_GRANT")
        self.assertEqual(self._counts(user_id), before)
        approved = self._approve(plan)
        result = self._apply(approved, operator_id="synthetic-operator-p08")
        self.assertEqual(result["status"], "APPLIED")
        self.assertEqual(self._active_grants(user_id), EXPECTED_ADMIN_DEFAULT_CAPABILITIES)
        self.assertEqual(
            self._audit_count(user_id, "RECONCILIATION_APPLIED"),
            len(EXPECTED_ADMIN_DEFAULT_CAPABILITIES),
        )
        with psycopg.connect(self.cluster.dsn) as connection:
            events = connection.execute(
                "SELECT action_type, detail FROM sgi_audit_events WHERE entity_id = %s AND action_type = %s ORDER BY occurred_at, event_id",
                (user_id, "RECONCILIATION_APPLIED"),
            ).fetchall()
            connection.commit()
        self._assert_exact_reconciliation_events(
            events,
            action_type="RECONCILIATION_APPLIED",
            before="INACTIVE",
            after="ACTIVE",
            plan=approved,
        )

        # Provas negativas: cardinalidade igual não basta; identidade,
        # conteúdo e vínculo do plano também precisam corresponder.
        wrong_identity = list(events)
        observed_capability = next(
            field
            for field in wrong_identity[0][1].split(";")
            if field.startswith("capability=")
        )
        wrong_identity[0] = (
            wrong_identity[0][0],
            wrong_identity[0][1].replace(
                observed_capability,
                "capability=EXPORT_DATA",
                1,
            ),
        )
        duplicate = list(events[:-1]) + [events[0]]
        wrong_content = list(events)
        wrong_content[0] = (
            wrong_content[0][0],
            wrong_content[0][1].replace("after=ACTIVE", "after=INACTIVE", 1),
        )
        wrong_plan = list(events)
        wrong_plan[0] = (
            wrong_plan[0][0],
            wrong_plan[0][1].replace(
                f"plan_id={approved['plan_id']}",
                "plan_id=wrong-plan",
                1,
            ),
        )
        for malformed in (wrong_identity, duplicate, wrong_content, wrong_plan):
            with self.assertRaises(AssertionError):
                self._assert_exact_reconciliation_events(
                    malformed,
                    action_type="RECONCILIATION_APPLIED",
                    before="INACTIVE",
                    after="ACTIVE",
                    plan=approved,
                )

    def test_t1502_revoked_default_is_preserved_without_auto_restore(self) -> None:
        defaults = self._all_defaults(UserProfile.ADMINISTRADOR)
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            capabilities=tuple(item for item in defaults if item is not Capability.VIEW_AUDIT),
            provisioning_event=True,
        )
        with psycopg.connect(self.cluster.dsn) as connection:
            now = datetime.now(UTC)
            connection.execute(
                """
                INSERT INTO sgi_user_capability_grants
                    (user_id, capability, active, granted_at, revoked_at, updated_at)
                VALUES (%s, 'VIEW_AUDIT', FALSE, %s, %s, %s)
                """,
                (user_id, now, now, now),
            )
            self._audit(
                connection,
                user_id=user_id,
                action_type="CAPABILITY_REVOKED",
                detail="entity=user_privilege;kind=CAPABILITY;capability=VIEW_AUDIT;before=ACTIVE;after=INACTIVE;result=SUCCESS",
            )
            connection.commit()
        plan = self._plan()
        account = self._plan_account(plan, user_id)
        self.assertNotIn("VIEW_AUDIT", [item["capability"] for item in account["proposed_changes"]])
        self.assertIn("VIEW_AUDIT", account["decision_reasons"]["intentionally_revoked_defaults"])

    def test_t1503_ambiguous_default_requires_human_decision(self) -> None:
        user_id = self._account(UserProfile.ADMINISTRADOR, provisioning_event=True)
        account = self._plan_account(self._plan(), user_id)
        self.assertTrue(account["human_decision_required"])
        self.assertEqual(account["classification"], "DEFAULT_ABSENT_HUMAN_DECISION")

    def test_t1504_incompatible_grant_has_no_effect_and_is_not_mass_revoked(self) -> None:
        defaults = self._all_defaults(UserProfile.ADMINISTRADOR)
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            capabilities=defaults + (Capability.SUBMIT_OWN_CERTIFICATES,),
            provisioning_event=True,
        )
        account = self._plan_account(self._plan(), user_id)
        self.assertIn("SUBMIT_OWN_CERTIFICATES", account["grants_incompatible_with_profile"])
        self.assertTrue(account["human_decision_required"])
        self.assertIn(Capability.SUBMIT_OWN_CERTIFICATES.value, self._active_grants(user_id))

    def test_t1505_t1506_conditional_grants_are_preserved_or_left_absent(self) -> None:
        defaults = self._all_defaults(UserProfile.VALIDADOR)
        present_id = self._account(
            UserProfile.VALIDADOR,
            capabilities=defaults + (Capability.VIEW_AUDIT,),
            provisioning_event=True,
        )
        absent_id = self._account(
            UserProfile.VALIDADOR,
            capabilities=defaults,
            provisioning_event=True,
        )
        plan = self._plan()
        present = self._plan_account(plan, present_id)
        absent = self._plan_account(plan, absent_id)
        self.assertIn(Capability.VIEW_AUDIT.value, present["items_without_change"])
        self.assertIn(Capability.VIEW_AUDIT.value, absent["conditional_capabilities"])
        self.assertNotIn(Capability.VIEW_AUDIT.value, [item["capability"] for item in absent["proposed_changes"]])

    def test_t1507_expired_delegation_is_not_renewed(self) -> None:
        user_id = self._account(UserProfile.VALIDADOR, capabilities=self._all_defaults(UserProfile.VALIDADOR), provisioning_event=True)
        with psycopg.connect(self.cluster.dsn) as connection:
            now = datetime.now(UTC)
            connection.execute(
                """
                INSERT INTO sgi_courses (course_id, name, code, active, created_at, updated_at)
                VALUES (%s, 'P08 expired course', %s, TRUE, %s, %s)
                """,
                (f"p08-course-{self.suffix}", f"P08-{self.suffix}", now, now),
            )
            connection.execute(
                """
                INSERT INTO sgi_validator_courses
                    (assignment_id, user_id, course_id, can_parameterize_rules, active,
                     created_at, updated_at, valid_from, valid_to)
                VALUES (%s, %s, %s, FALSE, TRUE, %s, %s, %s, %s)
                """,
                (str(uuid4()), user_id, f"p08-course-{self.suffix}", now, now, now - timedelta(days=2), now - timedelta(days=1)),
            )
            connection.commit()
        account = self._plan_account(self._plan(), user_id)
        self.assertIn(f"p08-course-{self.suffix}", account["expired_delegations"])
        self.assertEqual(account["proposed_changes"], [])

    def test_t1508_t1509_inactive_and_reserved_are_not_activated(self) -> None:
        inactive_id = self._account(UserProfile.ADMINISTRADOR, active=False, status="INATIVA", provisioning_event=True)
        reserved_id = self._account(UserProfile.ADMINISTRADOR, capabilities=self._all_defaults(UserProfile.ADMINISTRADOR), provisioning_event=True)
        plan = self._plan()
        inactive = self._plan_account(plan, inactive_id)
        reserved = self._plan_account(plan, reserved_id)
        self.assertEqual(inactive["proposed_changes"], [])
        self.assertEqual(inactive["classification"], "IDENTITY_INACTIVE_NO_ACTION")
        self.assertIn(Capability.AUTHORIZE_RETROACTIVE_RECALCULATION.value, reserved["reserved_capabilities"])
        self.assertNotIn(Capability.AUTHORIZE_RETROACTIVE_RECALCULATION.value, self._active_grants(reserved_id))

    def test_t1510_dry_run_is_read_only_and_target_guard_is_fail_closed(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        before = self._counts(user_id)
        self._plan()
        self.assertEqual(self._counts(user_id), before)
        with self.assertRaises(ReconciliationError):
            validate_isolated_target(
                "postgresql://u:p@remote.example/sgi_prod",
                environment="local-isolated",
                authorization=self.cluster.authorization,
            )

    def test_t1520_disposable_authorization_rejects_operational_targets_before_connection(self) -> None:
        authorization = self.cluster.authorization
        cases = (
            ("authorization missing", self.cluster.dsn, None, "explicit disposable PostgreSQL cluster authorization"),
            (
                "operational port 5432",
                f"postgresql://{authorization.user}:x@127.0.0.1:5432/{authorization.database_name}",
                authorization,
                "Operational PostgreSQL ports",
            ),
            (
                "operational port 5433",
                f"postgresql://{authorization.user}:x@127.0.0.1:5433/{authorization.database_name}",
                authorization,
                "Operational PostgreSQL ports",
            ),
            (
                "synthetic database mismatch",
                f"postgresql://{authorization.user}:x@127.0.0.1:{authorization.port}/sgi_e2e_not_authorized",
                authorization,
                "DSN target diverges",
            ),
            (
                "authorization mismatch",
                self.cluster.dsn,
                replace(authorization, port=authorization.port + 1),
                "DSN target diverges|marker diverges",
            ),
            ("DSN override", self.cluster.dsn + "?port=5432", authorization, "parameters that can change"),
        )
        approved = self._approve(self._plan())
        with patch.object(reconciliation_service.psycopg, "connect") as connect:
            for label, dsn, supplied_authorization, expected_gate in cases:
                with self.subTest(entrypoint="build_dry_run_plan", case=label):
                    with self.assertRaisesRegex(ReconciliationError, expected_gate):
                        build_dry_run_plan(
                            dsn,
                            environment="local-isolated",
                            authorization=supplied_authorization,
                        )
                with self.subTest(entrypoint="apply_plan", case=label):
                    with self.assertRaisesRegex(ReconciliationError, expected_gate):
                        apply_plan(
                            dsn,
                            approved,
                            operator_id="synthetic-operator-p08",
                            authorization=supplied_authorization,
                        )
                with self.subTest(entrypoint="validate_isolated_target", case=label):
                    with self.assertRaisesRegex(ReconciliationError, expected_gate):
                        validate_isolated_target(
                            dsn,
                            environment="local-isolated",
                            authorization=supplied_authorization,
                        )
        connect.assert_not_called()

        accepted = validate_isolated_target(
            self.cluster.dsn,
            environment="local-isolated",
            authorization=authorization,
        )
        self.assertEqual(accepted["database_name"], authorization.database_name)
        self.assertEqual(accepted["port"], authorization.port)
        plan = self._plan()
        expected_data_directory = str(Path(authorization.data_dir).resolve())
        if os.name == "nt":
            expected_data_directory = expected_data_directory.lower()
        self.assertEqual(plan["target"]["data_directory"], expected_data_directory)
        self.assertEqual(
            plan["target"]["cluster_system_identifier"],
            authorization.cluster_system_identifier,
        )
        with self.assertRaises(ReconciliationError):
            validate_isolated_target(
                "postgresql://u:p@127.0.0.1/sgi_prod",
                environment="local-isolated",
                authorization=self.cluster.authorization,
            )

    def test_c04_effective_cluster_identity_gates_fail_closed_before_business_reads(self) -> None:
        authorization = self.cluster.authorization
        preliminary = validate_isolated_target(
            self.cluster.dsn,
            environment="local-isolated",
            authorization=authorization,
        )
        base_row = {
            "database_name": authorization.database_name,
            "database_oid": "synthetic-database-oid",
            "connection_role": authorization.user,
            "server_address": "127.0.0.1",
            "server_port": authorization.port,
            "postmaster_start_time": datetime.now(UTC),
            "data_directory_hex": authorization.data_dir.encode("utf-8").hex(),
            "cluster_system_identifier": authorization.cluster_system_identifier,
            "server_version": "PostgreSQL 16 synthetic",
        }
        cases = (
            ("non-loopback effective address", {"server_address": "192.0.2.10"}, "server address is not loopback"),
            ("divergent effective data directory", {"data_directory_hex": "F:/not-the-authorized-cluster/data".encode("utf-8").hex()}, "data directory does not match"),
            ("divergent effective identity", {"cluster_system_identifier": "different-system"}, "cluster identity does not match"),
            ("unprovable effective identity", {"cluster_system_identifier": None}, "identity could not be proven"),
        )
        for label, override, expected_gate in cases:
            with self.subTest(case=label):
                connection = MagicMock()
                cursor = connection.cursor.return_value.__enter__.return_value
                cursor.fetchone.return_value = {**base_row, **override}
                with self.assertRaisesRegex(ReconciliationError, expected_gate):
                    reconciliation_service._inspect_target_connection(
                        connection,
                        preliminary,
                        authorization,
                    )
                self.assertEqual(cursor.execute.call_count, 1)
                self.assertNotIn("sgi_user_accounts", cursor.execute.call_args.args[0])

    def test_t1512_idempotency_and_t1513_stale_plan(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        approved = self._approve(self._plan())
        first = self._apply(approved, operator_id="synthetic-operator-p08")
        second = self._apply(approved, operator_id="synthetic-operator-p08")
        self.assertEqual(first["status"], "APPLIED")
        self.assertEqual(second["status"], "IDEMPOTENT_NOOP")
        self.assertEqual(
            self._audit_count(user_id, "RECONCILIATION_APPLIED"),
            len(EXPECTED_ADMIN_DEFAULT_CAPABILITIES),
        )

        stale_user = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        stale_plan = self._approve(self._plan())
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_user_capability_grants
                    (user_id, capability, active, granted_at, revoked_at, updated_at)
                VALUES (%s, %s, TRUE, clock_timestamp(), NULL, clock_timestamp())
                """,
                (stale_user, Capability.EXPORT_DATA.value),
            )
            connection.commit()
        with self.assertRaises(ReconciliationError):
            self._apply(stale_plan, operator_id="synthetic-operator-p08")

    def test_t1514_t1515_t1517_rollback_and_later_change_protection(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        approved = self._approve(self._plan())
        self._apply(approved, operator_id="synthetic-operator-p08")
        result = self._rollback(approved, operator_id="synthetic-operator-p08")
        self.assertEqual(result["status"], "ROLLED_BACK")
        self.assertEqual(self._active_grants(user_id), set())
        self.assertEqual(
            self._audit_count(user_id, "RECONCILIATION_ROLLED_BACK"),
            len(EXPECTED_ADMIN_DEFAULT_CAPABILITIES),
        )

        later_user = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        later_plan = self._approve(self._plan())
        self._apply(later_plan, operator_id="synthetic-operator-p08")
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                "UPDATE sgi_user_capability_grants SET active = FALSE, revoked_at = clock_timestamp(), updated_at = clock_timestamp() WHERE user_id = %s AND capability = %s",
                (later_user, Capability.VIEW_AUDIT.value),
            )
            connection.commit()
        with self.assertRaises(ReconciliationError):
            self._rollback(later_plan, operator_id="synthetic-operator-p08")

    def test_t1516_preserves_identity_scope_vigency_and_existing_history(self) -> None:
        defaults = self._all_defaults(UserProfile.VALIDADOR)
        missing = defaults[0]
        user_id = self._account(
            UserProfile.VALIDADOR,
            capabilities=tuple(defaults[1:]),
            provisioning_event=True,
            historical_baseline=True,
        )
        course_id = f"p08-course-{self.suffix}-t1516"
        with psycopg.connect(self.cluster.dsn) as connection:
            now = datetime.now(UTC)
            connection.execute(
                "INSERT INTO sgi_courses (course_id, name, code, active, created_at, updated_at) VALUES (%s, %s, %s, TRUE, %s, %s)",
                (course_id, "P08 T15.16 course", f"P08-{self.suffix}-T1516", now, now),
            )
            connection.execute(
                """
                INSERT INTO sgi_validator_courses
                    (assignment_id, user_id, course_id, can_parameterize_rules, active,
                     created_at, updated_at, valid_from, valid_to)
                VALUES (%s, %s, %s, TRUE, TRUE, %s, %s, %s, NULL)
                """,
                (str(uuid4()), user_id, course_id, now, now, now),
            )
            before = connection.execute(
                "SELECT a.user_id, a.profile, a.status, a.active, a.created_at, a.updated_at, p.version FROM sgi_user_accounts AS a LEFT JOIN sgi_user_privilege_states AS p USING (user_id) WHERE a.user_id = %s",
                (user_id,),
            ).fetchone()
            before_grants = connection.execute(
                "SELECT capability, active, granted_at, revoked_at, updated_at FROM sgi_user_capability_grants WHERE user_id = %s ORDER BY capability",
                (user_id,),
            ).fetchall()
            before_delegations = connection.execute(
                "SELECT course_id, active, can_parameterize_rules, valid_from, valid_to FROM sgi_validator_courses WHERE user_id = %s ORDER BY course_id",
                (user_id,),
            ).fetchall()
            before_history = connection.execute(
                "SELECT action_type, detail FROM sgi_audit_events WHERE entity_id = %s ORDER BY occurred_at, event_id",
                (user_id,),
            ).fetchall()
            connection.commit()
        plan = self._plan()
        account = self._plan_account(plan, user_id)
        self.assertEqual([item["capability"] for item in account["proposed_changes"]], [missing.value])
        approved = self._approve(plan)
        application = self._apply(approved, operator_id="synthetic-operator-p08")
        verification = self._verify(approved)
        self.assertEqual(application["status"], "APPLIED")
        self.assertTrue(all(item["matches_after"] for item in verification["items"]))
        with psycopg.connect(self.cluster.dsn) as connection:
            after = connection.execute(
                "SELECT a.user_id, a.profile, a.status, a.active, a.created_at, a.updated_at, p.version FROM sgi_user_accounts AS a LEFT JOIN sgi_user_privilege_states AS p USING (user_id) WHERE a.user_id = %s",
                (user_id,),
            ).fetchone()
            after_grants = connection.execute(
                "SELECT capability, active, granted_at, revoked_at, updated_at FROM sgi_user_capability_grants WHERE user_id = %s ORDER BY capability",
                (user_id,),
            ).fetchall()
            after_delegations = connection.execute(
                "SELECT course_id, active, can_parameterize_rules, valid_from, valid_to FROM sgi_validator_courses WHERE user_id = %s ORDER BY course_id",
                (user_id,),
            ).fetchall()
            after_history = connection.execute(
                "SELECT action_type, detail FROM sgi_audit_events WHERE entity_id = %s ORDER BY occurred_at, event_id",
                (user_id,),
            ).fetchall()
            connection.commit()
        self.assertEqual(before[:6], after[:6])
        existing_after = [row for row in after_grants if row[0] != missing.value]
        self.assertEqual(existing_after, before_grants)
        new_grant = next(row for row in after_grants if row[0] == missing.value)
        self.assertTrue(new_grant[1])
        self.assertEqual(after_delegations, before_delegations)
        self.assertEqual(after_history[: len(before_history)], before_history)
        self.assertEqual(
            [row[0] for row in after_history[len(before_history) :]],
            ["RECONCILIATION_APPLIED"],
        )
        self.assertEqual(after[6], before[6] + 1)

        self._rollback(approved, operator_id="synthetic-operator-p08")
        with psycopg.connect(self.cluster.dsn) as connection:
            rolled_back = connection.execute(
                "SELECT active FROM sgi_user_capability_grants WHERE user_id = %s AND capability = %s",
                (user_id, missing.value),
            ).fetchone()[0]
            version_after_rollback = connection.execute(
                "SELECT version FROM sgi_user_privilege_states WHERE user_id = %s",
                (user_id,),
            ).fetchone()[0]
            connection.commit()
        self.assertFalse(rolled_back)
        self.assertEqual(version_after_rollback, before[6] + 2)

    def test_t1519_failed_application_is_atomic(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        approved = self._approve(self._plan())
        with self.assertRaises(RuntimeError):
            self._apply(
                approved,
                operator_id="synthetic-operator-p08",
                failure_after=1,
            )
        self.assertEqual(self._active_grants(user_id), set())
        self.assertEqual(self._audit_count(user_id, "RECONCILIATION_APPLIED"), 0)

    def test_t1520_service_revalidates_policy_and_change_eligibility(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        approved = self._approve(self._plan())
        before = self._counts(user_id)

        invalid_policy = deepcopy(approved)
        invalid_policy["policy"] = "P08-F07-T15-G10-tampered"
        invalid_policy["plan_sha256"] = plan_fingerprint(invalid_policy)
        with self.assertRaises(ReconciliationError):
            self._apply(invalid_policy, operator_id="synthetic-operator-p08")

        invalid_change = deepcopy(approved)
        invalid_change["changes"][0]["capability"] = Capability.VIEW_AUDIT.value
        invalid_change["plan_sha256"] = plan_fingerprint(invalid_change)
        with self.assertRaises(ReconciliationError):
            self._apply(invalid_change, operator_id="synthetic-operator-p08")
        self.assertEqual(self._counts(user_id), before)

    def test_t1521_target_instance_and_schema_are_revalidated_on_operations(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        approved = self._approve(self._plan())
        invalid_target = deepcopy(approved)
        invalid_target["target"]["instance_fingerprint"] = "0" * 64
        invalid_target["plan_sha256"] = plan_fingerprint(invalid_target)
        invalid_target["approval"]["approved_plan_sha256"] = invalid_target["plan_sha256"]
        invalid_target["approval"]["approved_at"] = datetime.now(UTC).isoformat()
        for operation in ("apply", "verify", "rollback"):
            with self.subTest(operation=operation):
                with self.assertRaisesRegex(ReconciliationError, "not bound|identity"):
                    if operation == "apply":
                        self._apply(invalid_target, operator_id="synthetic-operator-p08")
                    elif operation == "verify":
                        self._verify(invalid_target)
                    else:
                        self._rollback(invalid_target, operator_id="synthetic-operator-p08")
        self.assertEqual(self._active_grants(user_id), set())

    def test_t1522_provisioning_without_per_capability_history_is_human_only(self) -> None:
        user_id = self._account(UserProfile.ADMINISTRADOR, provisioning_event=True)
        account = self._plan_account(self._plan(), user_id)
        self.assertEqual(account["proposed_changes"], [])
        self.assertTrue(account["human_decision_required"])
        self.assertEqual(account["classification"], "DEFAULT_ABSENT_HUMAN_DECISION")

    def test_t1521_effective_connection_divergence_is_rejected_before_reads(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        approved = self._approve(self._plan())
        before = self._counts(user_id)
        expected_identity = reconciliation_service._target_without_label(approved["target"])
        diverged_identity = {
            **expected_identity,
            "instance_fingerprint": "f" * 64,
        }

        with patch.object(
            reconciliation_service,
            "_inspect_target_connection",
            return_value=diverged_identity,
        ) as inspect:
            with self.assertRaises(ReconciliationError):
                apply_plan(
                    self.cluster.dsn,
                    approved,
                    operator_id="synthetic-operator-p08",
                    authorization=self.cluster.authorization,
                )
            self.assertEqual(inspect.call_count, 1)
        self.assertEqual(self._counts(user_id), before)

    def test_t1522_schema_binding_and_target_url_overrides_fail_closed(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        approved = self._approve(self._plan())
        before = self._counts(user_id)
        with self.assertRaises(ReconciliationError):
            validate_isolated_target(
                self.cluster.dsn + "?options=-c%20search_path%3Dpg_temp",
                environment="local-isolated",
                authorization=self.cluster.authorization,
            )

        shadow_schema = f"p08_shadow_{self.suffix}"
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(f'CREATE SCHEMA "{shadow_schema}"')
            connection.execute(
                f'CREATE TABLE "{shadow_schema}".sgi_user_accounts (marker text)'
            )
            connection.execute(
                f'INSERT INTO "{shadow_schema}".sgi_user_accounts VALUES (\'untouched\')'
            )
            connection.commit()
        invalid_schema = deepcopy(approved)
        invalid_schema["target"]["schema"] = shadow_schema
        invalid_schema["plan_sha256"] = plan_fingerprint(invalid_schema)
        invalid_schema["approval"]["approved_plan_sha256"] = invalid_schema["plan_sha256"]
        invalid_schema["approval"]["approved_at"] = datetime.now(UTC).isoformat()
        for operation in ("apply", "verify", "rollback"):
            with self.subTest(operation=operation):
                with self.assertRaisesRegex(ReconciliationError, "schema|Schema|fingerprint"):
                    if operation == "apply":
                        self._apply(invalid_schema, operator_id="synthetic-operator-p08")
                    elif operation == "verify":
                        self._verify(invalid_schema)
                    else:
                        self._rollback(invalid_schema, operator_id="synthetic-operator-p08")
        with psycopg.connect(self.cluster.dsn) as connection:
            marker = connection.execute(
                f'SELECT marker FROM "{shadow_schema}".sgi_user_accounts'
            ).fetchone()[0]
            connection.commit()
        self.assertEqual(marker, "untouched")
        self.assertEqual(self._counts(user_id), before)

    def test_t1521_approval_binds_current_content_and_requires_new_approval(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        plan = self._plan()
        approved = self._approve(plan)
        self.assertEqual(
            approved["approval"]["approved_plan_sha256"], approved["plan_sha256"]
        )
        before = self._counts(user_id)

        def assert_all_operation_gates_reject(candidate: dict, label: str) -> None:
            for operation in ("apply", "verify", "rollback"):
                with self.subTest(case=label, operation=operation):
                    with self.assertRaises(ReconciliationError):
                        if operation == "apply":
                            self._apply(candidate, operator_id="synthetic-operator-p08")
                        elif operation == "verify":
                            self._verify(candidate)
                        else:
                            self._rollback(candidate, operator_id="synthetic-operator-p08")

        approval_missing = deepcopy(plan)
        approval_missing["approval"] = {
            "approved": False,
            "approved_by": None,
            "approval_reference": None,
            "approved_at": None,
        }
        assert_all_operation_gates_reject(approval_missing, "approval missing")

        approved_hash_missing = deepcopy(approved)
        del approved_hash_missing["approval"]["approved_plan_sha256"]
        assert_all_operation_gates_reject(approved_hash_missing, "approved hash missing")

        approved_hash_inconsistent = deepcopy(approved)
        approved_hash_inconsistent["approval"]["approved_plan_sha256"] = "0" * 64
        assert_all_operation_gates_reject(approved_hash_inconsistent, "approved hash inconsistent")

        approved_before_generation = deepcopy(approved)
        generated_at = datetime.fromisoformat(plan["generated_at"])
        approved_before_generation["approval"]["approved_at"] = (
            generated_at - timedelta(seconds=1)
        ).isoformat()
        assert_all_operation_gates_reject(approved_before_generation, "approval before generation")
        self.assertEqual(self._counts(user_id), before)

        without_recalculation = deepcopy(approved)
        without_recalculation["target"]["label"] = "tampered-after-approval"
        assert_all_operation_gates_reject(without_recalculation, "content changed without recalculation")

        recalculated = deepcopy(without_recalculation)
        recalculated["plan_sha256"] = plan_fingerprint(recalculated)
        assert_all_operation_gates_reject(recalculated, "content recalculated with prior approval")
        newly_approved = self._approve(recalculated)
        result = self._apply(newly_approved, operator_id="synthetic-operator-p08")
        self.assertEqual(result["status"], "APPLIED")
        self.assertTrue(all(item["matches_after"] for item in self._verify(newly_approved)["items"]))
        self._rollback(newly_approved, operator_id="synthetic-operator-p08")
        self.assertNotEqual(self._counts(user_id), before)

    def test_t1522_runtime_rebuild_blocks_mixed_eligible_and_human_pending_account(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            capabilities=(Capability.SUBMIT_OWN_CERTIFICATES,),
            provisioning_event=True,
            historical_baseline=True,
        )
        plan = self._plan()
        account = self._plan_account(plan, user_id)
        self.assertTrue(account["human_decision_required"])
        manipulated = deepcopy(plan)
        manipulated["human_decision_required"] = []
        manipulated["blocked_items"] = []
        for item in manipulated["accounts"]:
            if item["user_id"] == user_id:
                item["human_decision_required"] = False
                item["blocked_items"] = []
                item["classification"] = "DEFAULT_NEVER_GRANTED_PROPOSE_GRANT"
                candidate = deepcopy(item["informational_proposed_changes"][0])
                item["proposed_changes"] = [candidate]
                manipulated["changes"].append(
                    {
                        "user_id": user_id,
                        **candidate,
                        "state_before_fingerprint": item["state_before_fingerprint"],
                        "state_after_fingerprint": item["state_after_fingerprint"],
                    }
                )
        manipulated["plan_sha256"] = plan_fingerprint(manipulated)
        approved = self._approve(manipulated)
        before = self._counts(user_id)
        with self.assertRaises(ReconciliationError):
            apply_plan(
                self.cluster.dsn,
                approved,
                operator_id="synthetic-operator-p08",
                authorization=self.cluster.authorization,
            )
        self.assertEqual(self._counts(user_id), before)

    def test_t1523_mixed_accounts_keep_diagnostics_but_apply_only_eligible_accounts(self) -> None:
        account_a = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        account_b = self._account(
            UserProfile.ADMINISTRADOR,
            capabilities=(Capability.SUBMIT_OWN_CERTIFICATES,),
            provisioning_event=True,
            historical_baseline=True,
        )
        account_c = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        admin_defaults = self._all_defaults(UserProfile.ADMINISTRADOR)
        account_d = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
            historical_baseline_capabilities=(admin_defaults[0],),
        )
        before_b = self._counts(account_b)
        before_d = self._counts(account_d)
        before_d_version = self._privilege_version(account_d)
        plan = self._plan()
        p08_accounts = {account_a, account_b, account_c, account_d}
        self.assertEqual(
            set(plan["human_decision_required"]).intersection(p08_accounts),
            {account_b, account_d},
        )
        self.assertEqual(
            {change["user_id"] for change in plan["changes"]}.intersection(p08_accounts),
            {account_a, account_c},
        )
        b_entry = self._plan_account(plan, account_b)
        self.assertTrue(b_entry["informational_proposed_changes"])
        self.assertEqual(b_entry["proposed_changes"], [])
        d_entry = self._plan_account(plan, account_d)
        self.assertTrue(d_entry["informational_proposed_changes"])
        self.assertEqual(d_entry["proposed_changes"], [])

        approved = self._approve(plan)
        application = self._apply(approved, operator_id="synthetic-operator-p08")
        verification = self._verify(approved)
        self.assertEqual(application["status"], "APPLIED")
        self.assertTrue(verification["items"])
        self.assertTrue(all(item["matches_after"] for item in verification["items"]))
        expected_defaults = {item.value for item in self._all_defaults(UserProfile.ADMINISTRADOR)}
        self.assertEqual(self._active_grants(account_a), expected_defaults)
        self.assertEqual(self._active_grants(account_c), expected_defaults)
        self.assertEqual(self._active_grants(account_b), {Capability.SUBMIT_OWN_CERTIFICATES.value})
        self.assertEqual(self._counts(account_b), before_b)
        self.assertEqual(self._audit_count(account_b, "RECONCILIATION_APPLIED"), 0)
        self.assertEqual(self._active_grants(account_d), set())
        self.assertEqual(self._counts(account_d), before_d)
        self.assertEqual(self._privilege_version(account_d), before_d_version)

        self._rollback(approved, operator_id="synthetic-operator-p08")
        self.assertEqual(self._active_grants(account_a), set())
        self.assertEqual(self._active_grants(account_c), set())
        self.assertEqual(self._active_grants(account_b), {Capability.SUBMIT_OWN_CERTIFICATES.value})
        self.assertEqual(self._counts(account_b), before_b)
        self.assertEqual(self._active_grants(account_d), set())
        self.assertEqual(self._counts(account_d), before_d)
        self.assertEqual(self._privilege_version(account_d), before_d_version)

        manipulated = deepcopy(plan)
        b_item = self._plan_account(manipulated, account_b)
        candidate = deepcopy(b_item["informational_proposed_changes"][0])
        b_item["proposed_changes"] = [candidate]
        b_item["human_decision_required"] = False
        b_item["blocked_items"] = []
        manipulated["human_decision_required"] = []
        manipulated["blocked_items"] = [
            item for item in manipulated["blocked_items"] if item["user_id"] != account_b
        ]
        manipulated["changes"].append(
            {
                "user_id": account_b,
                **candidate,
                "state_before_fingerprint": b_item["state_before_fingerprint"],
                "state_after_fingerprint": b_item["state_after_fingerprint"],
            }
        )
        manipulated["plan_sha256"] = plan_fingerprint(manipulated)
        manipulated_approved = self._approve(manipulated)
        with self.assertRaises(ReconciliationError):
            self._apply(manipulated_approved, operator_id="synthetic-operator-p08")
        self.assertEqual(self._active_grants(account_b), {Capability.SUBMIT_OWN_CERTIFICATES.value})
        self.assertEqual(self._counts(account_b), before_b)

        manipulated_d = deepcopy(plan)
        d_item = self._plan_account(manipulated_d, account_d)
        candidate_d = deepcopy(d_item["informational_proposed_changes"][0])
        d_item["proposed_changes"] = [candidate_d]
        d_item["human_decision_required"] = False
        d_item["blocked_items"] = []
        manipulated_d["human_decision_required"] = [
            user for user in manipulated_d["human_decision_required"] if user != account_d
        ]
        manipulated_d["blocked_items"] = [
            item for item in manipulated_d["blocked_items"] if item["user_id"] != account_d
        ]
        manipulated_d["changes"] = [
            change for change in manipulated_d["changes"] if change["user_id"] == account_d
        ]
        manipulated_d["changes"].append(
            {
                "user_id": account_d,
                **candidate_d,
                "state_before_fingerprint": d_item["state_before_fingerprint"],
                "state_after_fingerprint": d_item["state_after_fingerprint"],
            }
        )
        manipulated_d["plan_sha256"] = plan_fingerprint(manipulated_d)
        manipulated_d_approved = self._approve(manipulated_d)
        with self.assertRaisesRegex(ReconciliationError, "human decision|eligibility|classification"):
            self._apply(manipulated_d_approved, operator_id="synthetic-operator-p08")
        self.assertEqual(self._active_grants(account_d), set())
        self.assertEqual(self._counts(account_d), before_d)
        self.assertEqual(self._privilege_version(account_d), before_d_version)

    def test_t1518_schema_and_flyway_contract(self) -> None:
        schema = inspect_schema(self.cluster.dsn)
        self.assertEqual(schema.state, "MANAGED")
        self.assertEqual(schema.current_version, EXPECTED_SCHEMA_VERSION)
        versions = {
            int(path.name.removeprefix("V").split("__", 1)[0])
            for path in Path("backend/migrations/sql").glob("V*__*.sql")
        }
        self.assertEqual(str(max(versions)), EXPECTED_SCHEMA_VERSION)

    def test_c05_schema_guard_reuses_caller_connection_without_lifecycle_mutation(self) -> None:
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            before = connection.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"]
            result = inspect_schema(self.cluster.dsn, connection=connection)
            after = connection.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"]
            self.assertEqual(result.state, "MANAGED")
            self.assertEqual(before, after)
            self.assertFalse(connection.closed)
            connection.rollback()

    def _effective_identity_row(self) -> dict:
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT current_database() AS database_name,
                           (SELECT oid::text FROM pg_database WHERE datname = current_database()) AS database_oid,
                           current_user AS connection_role,
                           inet_server_addr()::text AS server_address,
                           inet_server_port() AS server_port,
                           pg_postmaster_start_time() AS postmaster_start_time,
                           encode(textsend(current_setting('data_directory')), 'hex') AS data_directory_hex,
                           (pg_control_system()).system_identifier::text AS cluster_system_identifier,
                           version() AS server_version
                    """
                )
                return dict(cursor.fetchone())

    def test_c05_identity_gate_precedes_schema_and_reconciliation_reads_for_all_entry_points(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        approved = self._approve(self._plan())
        before = self._counts(user_id)
        base_identity = self._effective_identity_row()
        scenarios = {
            "non-loopback address": {"server_address": "192.0.2.44"},
            "divergent data directory": {
                "data_directory_hex": "6e6f742d617574686f72697a65642d64617461"
            },
            "divergent cluster identifier": {"cluster_system_identifier": "0"},
            "identity unavailable": {"cluster_system_identifier": None},
        }
        operations = ("build", "apply", "verify", "rollback")

        for scenario, overrides in scenarios.items():
            for operation in operations:
                with self.subTest(scenario=scenario, operation=operation):
                    identity_row = {**base_identity, **overrides}
                    original_connect = reconciliation_service.psycopg.connect
                    connections: list[_RecordedConnection] = []

                    def connect(*args, **kwargs):
                        real_connection = original_connect(*args, **kwargs)
                        recorded = _RecordedConnection(real_connection, identity_row)
                        connections.append(recorded)
                        return recorded

                    with (
                        patch.object(
                            reconciliation_service.psycopg,
                            "connect",
                            side_effect=connect,
                        ),
                        patch.object(
                            reconciliation_service,
                            "inspect_schema",
                            wraps=reconciliation_service.inspect_schema,
                        ) as schema_inspect,
                        patch.object(
                            reconciliation_service,
                            "_load_snapshots",
                            wraps=reconciliation_service._load_snapshots,
                        ) as load_snapshots,
                        patch.object(
                            reconciliation_service,
                            "_runtime_snapshot",
                            wraps=reconciliation_service._runtime_snapshot,
                        ) as runtime_snapshot,
                        patch.object(
                            reconciliation_service,
                            "_runtime_snapshot_read_only",
                            wraps=reconciliation_service._runtime_snapshot_read_only,
                        ) as runtime_snapshot_read_only,
                    ):
                        with self.assertRaises(ReconciliationError):
                            if operation == "build":
                                build_dry_run_plan(
                                    self.cluster.dsn,
                                    authorization=self.cluster.authorization,
                                )
                            elif operation == "apply":
                                apply_plan(
                                    self.cluster.dsn,
                                    approved,
                                    operator_id="synthetic-operator-p08",
                                    authorization=self.cluster.authorization,
                                )
                            elif operation == "verify":
                                verify_plan_result(
                                    self.cluster.dsn,
                                    approved,
                                    authorization=self.cluster.authorization,
                                )
                            else:
                                rollback_plan(
                                    self.cluster.dsn,
                                    approved,
                                    operator_id="synthetic-operator-p08",
                                    authorization=self.cluster.authorization,
                                )

                    self.assertEqual(len(connections), 1)
                    self.assertEqual(schema_inspect.call_count, 0)
                    self.assertEqual(load_snapshots.call_count, 0)
                    self.assertEqual(runtime_snapshot.call_count, 0)
                    self.assertEqual(runtime_snapshot_read_only.call_count, 0)
                    self.assertEqual(len(connections[0].cursor_statements), 1)
                    self.assertIn("SELECT current_database()", connections[0].cursor_statements[0])
                    self.assertEqual(self._counts(user_id), before)

    def test_c05_authorized_connection_orders_identity_schema_and_business_reads(self) -> None:
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        base_identity = self._effective_identity_row()
        original_connect = reconciliation_service.psycopg.connect
        connections: list[_RecordedConnection] = []

        def connect(*args, **kwargs):
            real_connection = original_connect(*args, **kwargs)
            recorded = _RecordedConnection(real_connection, base_identity)
            connections.append(recorded)
            return recorded

        with patch.object(
            reconciliation_service.psycopg,
            "connect",
            side_effect=connect,
        ):
            plan = build_dry_run_plan(
                self.cluster.dsn,
                authorization=self.cluster.authorization,
            )
            approved = self._approve(plan)
            application = apply_plan(
                self.cluster.dsn,
                approved,
                operator_id="synthetic-operator-p08",
                authorization=self.cluster.authorization,
            )
            verification = verify_plan_result(
                self.cluster.dsn,
                approved,
                authorization=self.cluster.authorization,
            )
            rollback = rollback_plan(
                self.cluster.dsn,
                approved,
                operator_id="synthetic-operator-p08",
                authorization=self.cluster.authorization,
            )

        self.assertEqual(application["status"], "APPLIED")
        self.assertTrue(all(item["matches_after"] for item in verification["items"]))
        self.assertEqual(rollback["status"], "ROLLED_BACK")
        self.assertEqual(len(connections), 4)
        for connection in connections:
            identity_index = next(
                index
                for index, statement in enumerate(connection.cursor_statements)
                if "SELECT current_database()" in statement
            )
            schema_index = next(
                index
                for index, statement in enumerate(connection.cursor_statements)
                if "FROM pg_class" in statement
            )
            self.assertLess(identity_index, schema_index)
            self.assertIn("sgi_courses", "\n".join(connection.cursor_statements[schema_index:]))
        self.assertEqual(self._active_grants(user_id), set())

    def test_p08_materializes_synthetic_plan_application_and_rollback_evidence(self) -> None:
        configured_evidence_dir = (
            os.environ.get("SGI_P08_C04_EVIDENCE_DIR")
            or os.environ.get("SGI_P08_C03_EVIDENCE_DIR")
        )
        evidence_dir = Path(
            configured_evidence_dir
            or str(
                Path.cwd()
                / "P08-C04-EVIDENCIAS-TESTE"
                / f"run-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S.%fZ')}-{uuid4().hex[:8]}"
            )
        )
        if evidence_dir.exists():
            raise RuntimeError(
                f"Refusing to overwrite an existing P08-C04 evidence directory: {evidence_dir}"
            )
        evidence_dir.mkdir(parents=True, exist_ok=False)
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline=True,
        )
        plan = self._plan()
        approved = self._approve(plan)
        write_plan(plan, evidence_dir / "dry-run-plan.json")
        write_plan(approved, evidence_dir / "approved-plan.json")
        application = self._apply(approved, operator_id="synthetic-operator-p08")
        verification = self._verify(approved)
        rollback = self._rollback(approved, operator_id="synthetic-operator-p08")
        (evidence_dir / "application-result.json").write_text(
            json.dumps(application, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        (evidence_dir / "verification-result.json").write_text(
            json.dumps(verification, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        (evidence_dir / "rollback-result.json").write_text(
            json.dumps(rollback, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        (evidence_dir / "README.md").write_text(
            "Dados sintéticos P08-C04; execução independente; user_id="
            + user_id
            + ". Nenhuma conta real ou banco compartilhado foi utilizado.\n",
            encoding="utf-8",
        )
        self.assertEqual(application["status"], "APPLIED")
        self.assertEqual(rollback["status"], "ROLLED_BACK")

    def _plan_account(self, plan: dict, user_id: str) -> dict:
        return next(account for account in plan["accounts"] if account["user_id"] == user_id)

    def _active_grants(self, user_id: str) -> set[str]:
        with psycopg.connect(self.cluster.dsn) as connection:
            rows = connection.execute(
                "SELECT capability FROM sgi_user_capability_grants WHERE user_id = %s AND active",
                (user_id,),
            ).fetchall()
            connection.commit()
        return {str(row[0]) for row in rows}

    def _counts(self, user_id: str) -> tuple[int, int]:
        with psycopg.connect(self.cluster.dsn) as connection:
            grants = connection.execute(
                "SELECT COUNT(*) FROM sgi_user_capability_grants WHERE user_id = %s",
                (user_id,),
            ).fetchone()[0]
            audits = connection.execute(
                "SELECT COUNT(*) FROM sgi_audit_events WHERE entity_id = %s",
                (user_id,),
            ).fetchone()[0]
            connection.commit()
        return int(grants), int(audits)

    def _audit_count(self, user_id: str, action_type: str) -> int:
        with psycopg.connect(self.cluster.dsn) as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM sgi_audit_events WHERE entity_id = %s AND action_type = %s",
                (user_id, action_type),
            ).fetchone()[0]
            connection.commit()
        return int(count)

    def _privilege_version(self, user_id: str) -> int | None:
        with psycopg.connect(self.cluster.dsn) as connection:
            version = connection.execute(
                "SELECT version FROM sgi_user_privilege_states WHERE user_id = %s",
                (user_id,),
            ).fetchone()[0]
            connection.commit()
        return int(version) if version is not None else None
