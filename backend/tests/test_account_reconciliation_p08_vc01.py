from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

import backend.app.services.account_reconciliation as reconciliation_service
from backend.app.domain.authorization import Capability, default_capabilities_for_profile
from backend.app.domain.accounts import UserProfile
from backend.app.services.account_reconciliation import (
    ReconciliationError,
    apply_plan,
    approve_plan,
    build_dry_run_plan,
    plan_fingerprint,
    rollback_plan,
    verify_plan_result,
)
from backend.tests.migration_support import apply_migrations, reset_reference_seed
from backend.tests.postgres_support import PostgresTestCluster


class _VC01Fixture:
    cluster: PostgresTestCluster
    suffix: str

    def _all_defaults(self, profile: UserProfile) -> tuple[Capability, ...]:
        return tuple(default_capabilities_for_profile(profile))

    def _audit(self, connection: psycopg.Connection, *, user_id: str, action_type: str, detail: str) -> None:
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

    def _account(
        self,
        profile: UserProfile,
        *,
        capabilities: tuple[Capability, ...] = (),
        provisioning_event: bool = False,
        historical_baseline_capabilities: tuple[Capability, ...] | None = None,
    ) -> str:
        user_id = f"p08vc01-{self.suffix}-{profile.value.lower()}-{uuid4().hex[:8]}"
        now = datetime.now(UTC)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_user_accounts
                    (user_id, name, email, profile, password_hash, status, active,
                     created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, 'ATIVA', TRUE, %s, %s)
                """,
                (
                    user_id,
                    "P08 VC01 synthetic account",
                    f"{user_id}@example.invalid",
                    profile.value,
                    "synthetic-not-a-secret",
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
                    detail=f"entity=user_account;user_id={user_id};profile={profile.value};operation=PROVISIONED",
                )
            if historical_baseline_capabilities is not None:
                for capability in historical_baseline_capabilities:
                    self._audit(
                        connection,
                        user_id=user_id,
                        action_type="CAPABILITY_HISTORICAL_BASELINE",
                        detail=(
                            "entity=user_privilege;kind=CAPABILITY;"
                            f"user_id={user_id};profile={profile.value};"
                            f"capability={capability.value};historical_state=NEVER_GRANTED;"
                            f"evidence_id=vc01-baseline-{capability.value.lower()};"
                            "source=P08-VC01-synthetic-history"
                        ),
                    )
            connection.commit()
        return user_id

    def _insert_inactive_grant(self, user_id: str, capability: Capability) -> None:
        now = datetime.now(UTC)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                """
                INSERT INTO sgi_user_capability_grants
                    (user_id, capability, active, granted_at, revoked_at, updated_at)
                VALUES (%s, %s, FALSE, %s, %s, %s)
                """,
                (user_id, capability.value, now - timedelta(days=10), now - timedelta(days=2), now - timedelta(days=2)),
            )
            connection.commit()

    def _plan(self) -> dict:
        return build_dry_run_plan(
            self.cluster.dsn,
            authorization=self.cluster.authorization,
        )

    def _approve(self, plan: dict) -> dict:
        return approve_plan(
            plan,
            approved_by="human-reviewer-p08-vc01",
            approval_reference="DH-P08-VC01-SYNTHETIC-001",
        )

    def _apply(self, plan: dict) -> dict:
        return apply_plan(
            self.cluster.dsn,
            plan,
            operator_id="synthetic-operator-p08-vc01",
            authorization=self.cluster.authorization,
        )

    def _verify(self, plan: dict) -> dict:
        return verify_plan_result(
            self.cluster.dsn,
            plan,
            authorization=self.cluster.authorization,
        )

    def _rollback(self, plan: dict) -> dict:
        return rollback_plan(
            self.cluster.dsn,
            plan,
            operator_id="synthetic-operator-p08-vc01",
            authorization=self.cluster.authorization,
        )

    def _snapshot(self, user_id: str) -> dict:
        with psycopg.connect(self.cluster.dsn, row_factory=dict_row) as connection:
            account = connection.execute(
                """
                SELECT user_id, name, email, profile, status, active, created_at, updated_at
                FROM sgi_user_accounts WHERE user_id = %s
                """,
                (user_id,),
            ).fetchone()
            privilege = connection.execute(
                "SELECT user_id, version, updated_at FROM sgi_user_privilege_states WHERE user_id = %s",
                (user_id,),
            ).fetchone()
            grants = connection.execute(
                """
                SELECT user_id, capability, active, granted_at, revoked_at, updated_at
                FROM sgi_user_capability_grants WHERE user_id = %s ORDER BY capability
                """,
                (user_id,),
            ).fetchall()
            delegations = connection.execute(
                """
                SELECT assignment_id, user_id, course_id, can_parameterize_rules, active,
                       created_at, updated_at, valid_from, valid_to
                FROM sgi_validator_courses WHERE user_id = %s ORDER BY course_id
                """,
                (user_id,),
            ).fetchall()
            history = connection.execute(
                """
                SELECT event_id, actor_kind, actor_user_id, occurred_at, action_type,
                       detail, entity_type, entity_id, result
                FROM sgi_audit_events
                WHERE entity_id = %s OR detail LIKE %s
                ORDER BY occurred_at, event_id
                """,
                (user_id, f"%user_id={user_id};%"),
            ).fetchall()
            connection.commit()
        return {
            "account": dict(account) if account else None,
            "privilege": dict(privilege) if privilege else None,
            "grants": [dict(row) for row in grants],
            "delegations": [dict(row) for row in delegations],
            "history": [dict(row) for row in history],
        }

    def _write_evidence(self, name: str, payload: object) -> None:
        root = os.environ.get("SGI_P08_VC01_EVIDENCE_DIR")
        if not root:
            return
        path = Path(root)
        path.mkdir(parents=True, exist_ok=True)

        def default(value: object) -> str:
            if isinstance(value, datetime):
                return value.astimezone(UTC).isoformat()
            return str(value)

        (path / name).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=default) + "\n",
            encoding="utf-8",
            newline="\n",
        )

    def _plan_account(self, plan: dict, user_id: str) -> dict:
        return next(account for account in plan["accounts"] if account["user_id"] == user_id)

    def _tampered_with_new_approval(self, plan: dict, mutate) -> dict:
        tampered = deepcopy(plan)
        mutate(tampered)
        tampered["plan_sha256"] = plan_fingerprint(tampered)
        return self._approve(tampered)

    def _remove_account_rows(self) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute("DELETE FROM sgi_validator_courses WHERE user_id LIKE 'p08vc01-%'")
            connection.execute("DELETE FROM sgi_user_capability_grants WHERE user_id LIKE 'p08vc01-%'")
            connection.execute("DELETE FROM sgi_user_privilege_states WHERE user_id LIKE 'p08vc01-%'")
            connection.execute("DELETE FROM sgi_audit_events WHERE entity_id LIKE 'p08vc01-%' OR detail LIKE '%user_id=p08vc01-%'")
            connection.execute("DELETE FROM sgi_user_accounts WHERE user_id LIKE 'p08vc01-%'")
            connection.execute("DELETE FROM sgi_courses WHERE course_id LIKE 'p08vc01-course-%'")
            connection.commit()


class AccountReconciliationP08VC01Tests(_VC01Fixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start_disposable()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        apply_migrations(self.cluster.dsn)
        reset_reference_seed(self.cluster.dsn)
        self._remove_account_rows()
        self.suffix = uuid4().hex

    def test_vc01_01_t1516_full_snapshot_apply_verify_rollback_preservation(self) -> None:
        defaults = self._all_defaults(UserProfile.VALIDADOR)
        missing = defaults[0]
        existing = tuple(defaults[1:])
        user_id = self._account(
            UserProfile.VALIDADOR,
            capabilities=existing,
            provisioning_event=True,
            historical_baseline_capabilities=defaults,
        )
        if Capability.VIEW_AUDIT not in existing and Capability.VIEW_AUDIT != missing:
            self._insert_inactive_grant(user_id, Capability.VIEW_AUDIT)
        course_id = f"p08vc01-course-{self.suffix}"
        now = datetime.now(UTC)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute(
                "INSERT INTO sgi_courses (course_id, name, code, active, created_at, updated_at) VALUES (%s, %s, %s, TRUE, %s, %s)",
                (course_id, "P08 VC01 course", f"VC01-{self.suffix}", now, now),
            )
            connection.execute(
                """
                INSERT INTO sgi_validator_courses
                    (assignment_id, user_id, course_id, can_parameterize_rules, active,
                     created_at, updated_at, valid_from, valid_to)
                VALUES (%s, %s, %s, TRUE, TRUE, %s, %s, %s, %s)
                """,
                (str(uuid4()), user_id, course_id, now - timedelta(days=1), now, now - timedelta(days=1), now + timedelta(days=30)),
            )
            connection.commit()

        before = self._snapshot(user_id)
        plan = self._plan()
        account = self._plan_account(plan, user_id)
        self.assertEqual([item["capability"] for item in account["proposed_changes"]], [missing.value])
        approved = self._approve(plan)
        applied = self._apply(approved)
        after_apply = self._snapshot(user_id)
        self.assertEqual(applied["status"], "APPLIED")
        self.assertEqual(after_apply["account"], before["account"])
        self.assertEqual(after_apply["privilege"]["version"], before["privilege"]["version"] + 1)
        self.assertEqual(
            [row for row in after_apply["grants"] if row["capability"] != missing.value],
            before["grants"],
        )
        new_grant = next(row for row in after_apply["grants"] if row["capability"] == missing.value)
        self.assertTrue(new_grant["active"])
        self.assertIsNone(new_grant["revoked_at"])
        self.assertEqual(after_apply["delegations"], before["delegations"])
        self.assertEqual(after_apply["history"][: len(before["history"])], before["history"])
        new_apply_events = after_apply["history"][len(before["history"]):]
        self.assertEqual([event["action_type"] for event in new_apply_events], ["RECONCILIATION_APPLIED"])
        self.assertIn(f"capability={missing.value};", new_apply_events[0]["detail"])
        self._write_evidence("vc01-01-before.json", before)
        self._write_evidence("vc01-01-after-apply.json", after_apply)

        verify_before = self._snapshot(user_id)
        verified = self._verify(approved)
        verify_after = self._snapshot(user_id)
        self.assertTrue(all(item["matches_after"] for item in verified["items"]))
        self.assertEqual(verify_after, verify_before)
        self._write_evidence("vc01-01-after-verify.json", verify_after)

        rolled_back = self._rollback(approved)
        after_rollback = self._snapshot(user_id)
        self.assertEqual(rolled_back["status"], "ROLLED_BACK")
        self.assertEqual(after_rollback["account"], before["account"])
        self.assertEqual(after_rollback["privilege"]["version"], before["privilege"]["version"] + 2)
        self.assertEqual(
            [row for row in after_rollback["grants"] if row["capability"] != missing.value],
            before["grants"],
        )
        reverted = next(row for row in after_rollback["grants"] if row["capability"] == missing.value)
        self.assertFalse(reverted["active"])
        self.assertIsNotNone(reverted["revoked_at"])
        self.assertEqual(after_rollback["delegations"], before["delegations"])
        self.assertEqual(after_rollback["history"][: len(after_apply["history"])], after_apply["history"])
        self.assertEqual(
            [event["action_type"] for event in after_rollback["history"][len(after_apply["history"]):]],
            ["RECONCILIATION_ROLLED_BACK"],
        )
        self._write_evidence("vc01-01-after-rollback.json", after_rollback)

    def test_vc01_02_t1521_verify_and_rollback_six_approval_binding_gates(self) -> None:
        defaults = self._all_defaults(UserProfile.ADMINISTRADOR)
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline_capabilities=defaults,
        )
        plan = self._plan()
        approved = self._approve(plan)
        cases: list[tuple[str, dict, str]] = []
        missing = deepcopy(plan)
        missing["approval"] = {"approved": False, "approved_by": None, "approval_reference": None, "approved_at": None}
        cases.append(("approval-absent", missing, r"An explicit approved plan is required\."))
        hash_missing = deepcopy(approved)
        del hash_missing["approval"]["approved_plan_sha256"]
        cases.append(("approved-hash-absent", hash_missing, r"Approval is not bound to the current plan content\."))
        hash_inconsistent = deepcopy(approved)
        hash_inconsistent["approval"]["approved_plan_sha256"] = "0" * 64
        cases.append(("approved-hash-inconsistent", hash_inconsistent, r"Approval is not bound to the current plan content\."))
        temporal = deepcopy(approved)
        temporal["approval"]["approved_at"] = (datetime.fromisoformat(plan["generated_at"]) - timedelta(seconds=1)).isoformat()
        cases.append(("approval-temporally-invalid", temporal, r"approval\.approved_at predates plan generation\."))
        changed_without_recalc = deepcopy(approved)
        changed_without_recalc["target"]["label"] = "vc01-tampered-without-recalculation"
        cases.append(("content-changed-without-recalculation", changed_without_recalc, r"Plan fingerprint does not match its contents\."))
        changed_recalculated = deepcopy(changed_without_recalc)
        changed_recalculated["plan_sha256"] = plan_fingerprint(changed_recalculated)
        cases.append(("content-changed-with-recalculation-prior-approval", changed_recalculated, r"Approval is not bound to the current plan content\."))

        for label, candidate, expected in cases:
            before = self._snapshot(user_id)
            for operation in ("verify", "rollback"):
                with self.subTest(case=label, operation=operation):
                    with patch.object(reconciliation_service.psycopg, "connect") as connect:
                        with self.assertRaisesRegex(ReconciliationError, f"^{expected}$"):
                            self._verify(candidate) if operation == "verify" else self._rollback(candidate)
                        connect.assert_not_called()
                    self.assertEqual(self._snapshot(user_id), before)
            self._write_evidence(f"vc01-02-{label}-before.json", before)
            self._write_evidence(f"vc01-02-{label}-after.json", self._snapshot(user_id))

        newly_approved = self._approve(changed_recalculated)
        self.assertEqual(self._apply(newly_approved)["status"], "APPLIED")
        self.assertTrue(all(item["matches_after"] for item in self._verify(newly_approved)["items"]))
        self.assertEqual(self._rollback(newly_approved)["status"], "ROLLED_BACK")

    def test_vc01_03_t1522_structural_effective_identity_and_schema_fingerprint_gates(self) -> None:
        defaults = self._all_defaults(UserProfile.ADMINISTRADOR)
        user_id = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline_capabilities=defaults,
        )
        plan = self._plan()

        structural = self._tampered_with_new_approval(
            plan,
            lambda candidate: candidate["target"]["authorization"].update({"cluster_id": "vc01-structurally-tampered"}),
        )
        for operation in ("apply", "verify", "rollback"):
            with self.subTest(gate="A-structural", operation=operation):
                before = self._snapshot(user_id)
                with patch.object(reconciliation_service.psycopg, "connect") as connect:
                    with self.assertRaisesRegex(ReconciliationError, "^Supplied disposable cluster authorization does not match the approved plan\\.$"):
                        self._run_operation(operation, structural)
                    connect.assert_not_called()
                self.assertEqual(self._snapshot(user_id), before)

        original_identity = reconciliation_service._target_without_label(plan["target"])
        effective_identity = self._tampered_with_new_approval(
            plan,
            lambda candidate: candidate["target"].update({"instance_fingerprint": "0" * 64}),
        )
        for operation in ("apply", "verify", "rollback"):
            with self.subTest(gate="B-effective-identity", operation=operation):
                before = self._snapshot(user_id)
                with patch.object(reconciliation_service, "_inspect_target_connection", return_value=original_identity), \
                     patch.object(reconciliation_service, "_assert_schema") as assert_schema, \
                     patch.object(reconciliation_service, "_load_snapshots") as load_snapshots, \
                     patch.object(reconciliation_service, "_runtime_snapshot") as runtime_snapshot, \
                     patch.object(reconciliation_service, "_runtime_snapshot_read_only") as runtime_snapshot_ro:
                    with self.assertRaisesRegex(ReconciliationError, "^Effective PostgreSQL connection is not the identity bound to the plan\\.$"):
                        self._run_operation(operation, effective_identity)
                    assert_schema.assert_not_called()
                    load_snapshots.assert_not_called()
                    runtime_snapshot.assert_not_called()
                    runtime_snapshot_ro.assert_not_called()
                self.assertEqual(self._snapshot(user_id), before)

        schema_fingerprint = self._tampered_with_new_approval(
            plan,
            lambda candidate: candidate["schema"].update({"fingerprint": "0" * 64}),
        )
        for operation in ("apply", "verify", "rollback"):
            with self.subTest(gate="C-schema-fingerprint", operation=operation):
                before = self._snapshot(user_id)
                with patch.object(reconciliation_service, "_load_snapshots") as load_snapshots, \
                     patch.object(reconciliation_service, "_runtime_snapshot") as runtime_snapshot, \
                     patch.object(reconciliation_service, "_runtime_snapshot_read_only") as runtime_snapshot_ro, \
                     patch.object(reconciliation_service, "_bind_effective_schema") as bind_schema:
                    with self.assertRaisesRegex(ReconciliationError, "^Plan schema preflight no longer matches the target schema\\.$"):
                        self._run_operation(operation, schema_fingerprint)
                    load_snapshots.assert_not_called()
                    runtime_snapshot.assert_not_called()
                    runtime_snapshot_ro.assert_not_called()
                    bind_schema.assert_not_called()
                self.assertEqual(self._snapshot(user_id), before)
        self._write_evidence("vc01-03-gates.json", {"structural": "A", "effective_identity": "B", "schema_fingerprint": "C"})

    def _run_operation(self, operation: str, plan: dict) -> object:
        if operation == "apply":
            return self._apply(plan)
        if operation == "verify":
            return self._verify(plan)
        return self._rollback(plan)

    def test_vc01_04_t1523_mixed_accounts_preserve_blocked_accounts_through_cycle(self) -> None:
        defaults = self._all_defaults(UserProfile.ADMINISTRADOR)
        account_a = self._account(UserProfile.ADMINISTRADOR, provisioning_event=True, historical_baseline_capabilities=defaults)
        account_b = self._account(
            UserProfile.ADMINISTRADOR,
            capabilities=(Capability.SUBMIT_OWN_CERTIFICATES,),
            provisioning_event=True,
            historical_baseline_capabilities=defaults,
        )
        account_c = self._account(UserProfile.ADMINISTRADOR, provisioning_event=True, historical_baseline_capabilities=defaults)
        account_d = self._account(
            UserProfile.ADMINISTRADOR,
            provisioning_event=True,
            historical_baseline_capabilities=(defaults[0],),
        )
        before_b = self._snapshot(account_b)
        before_d = self._snapshot(account_d)
        plan = self._plan()
        selected = {account_a, account_c}
        self.assertEqual({change["user_id"] for change in plan["changes"] if change["user_id"] in {account_a, account_b, account_c, account_d}}, selected)
        self.assertEqual(set(plan["human_decision_required"]).intersection({account_a, account_b, account_c, account_d}), {account_b, account_d})
        approved = self._approve(plan)
        self.assertEqual(self._apply(approved)["status"], "APPLIED")
        self.assertTrue(all(item["matches_after"] for item in self._verify(approved)["items"]))
        self.assertEqual(self._snapshot(account_b), before_b)
        self.assertEqual(self._snapshot(account_d), before_d)
        self.assertEqual(self._rollback(approved)["status"], "ROLLED_BACK")
        self.assertEqual(self._snapshot(account_b), before_b)
        self.assertEqual(self._snapshot(account_d), before_d)
        self._write_evidence("vc01-04-mixed-blocked-before.json", {"B": before_b, "D": before_d})
        self._write_evidence("vc01-04-mixed-blocked-after.json", {"B": self._snapshot(account_b), "D": self._snapshot(account_d)})

    def _independent_human_gate_negative(self, blocked_kind: str) -> None:
        defaults = self._all_defaults(UserProfile.ADMINISTRADOR)
        if blocked_kind == "B":
            user_id = self._account(
                UserProfile.ADMINISTRADOR,
                capabilities=(Capability.SUBMIT_OWN_CERTIFICATES,),
                provisioning_event=True,
                historical_baseline_capabilities=defaults,
            )
        else:
            user_id = self._account(
                UserProfile.ADMINISTRADOR,
                provisioning_event=True,
                historical_baseline_capabilities=(defaults[0],),
            )
        current_plan = self._plan()
        entry = self._plan_account(current_plan, user_id)
        self.assertTrue(entry["human_decision_required"])
        candidate = deepcopy(entry["informational_proposed_changes"][0])
        entry["proposed_changes"] = [candidate]
        entry["human_decision_required"] = False
        entry["blocked_items"] = []
        current_plan["human_decision_required"] = [item for item in current_plan["human_decision_required"] if item != user_id]
        current_plan["blocked_items"] = [item for item in current_plan["blocked_items"] if item["user_id"] != user_id]
        current_plan["changes"].append({"user_id": user_id, **candidate, "state_before_fingerprint": entry["state_before_fingerprint"], "state_after_fingerprint": entry["state_after_fingerprint"]})
        current_plan["plan_sha256"] = plan_fingerprint(current_plan)
        approved = self._approve(current_plan)
        before = self._snapshot(user_id)
        with self.assertRaisesRegex(ReconciliationError, "^Current account classification requires human decision; automatic mutation is blocked\\.$"):
            self._apply(approved)
        after = self._snapshot(user_id)
        self.assertEqual(after, before)
        self._write_evidence(f"vc01-04-negative-{blocked_kind}-before.json", before)
        self._write_evidence(f"vc01-04-negative-{blocked_kind}-after.json", after)

    def test_vc01_04_negative_B_incompatible_requires_human_decision_on_current_state(self) -> None:
        self._independent_human_gate_negative("B")

    def test_vc01_04_negative_D_ambiguous_requires_human_decision_on_current_state(self) -> None:
        self._independent_human_gate_negative("D")


if __name__ == "__main__":
    unittest.main()
