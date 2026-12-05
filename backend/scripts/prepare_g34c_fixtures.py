from __future__ import annotations

import argparse
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

import psycopg
from psycopg.types.json import Jsonb

from backend.app.domain.accounts import UserProfile
from backend.app.domain.authorization import default_capabilities_for_profile
from backend.app.domain.security import ScryptPasswordHasher
from backend.app.services.academic_activity_catalog import academic_activity_checksum


EXPECTED_DATABASE = "sgi_e2e_local"
EXPECTED_HOST = "127.0.0.1"
EXPECTED_PORT = 5432
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,63}$")


def default_capability_values(profile: UserProfile) -> tuple[str, ...]:
    """Keep P0 accounts aligned with the approved profile collection."""
    return tuple(capability.value for capability in default_capabilities_for_profile(profile))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Prepare isolated SGI G3.4-C P0 fixtures.")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--manifest-path", type=Path, required=True)
    return parser.parse_args()


def require_target() -> str:
    if os.getenv("SGI_E2E_TARGET_CONFIRMED") != "1":
        raise RuntimeError("SGI_E2E_TARGET_CONFIRMED must be literal 1")
    if os.getenv("SGI_E2E_DATABASE_NAME") != EXPECTED_DATABASE:
        raise RuntimeError(f"SGI_E2E_DATABASE_NAME must be {EXPECTED_DATABASE}")
    dsn = os.getenv("SGI_DATABASE_URL")
    if not dsn:
        raise RuntimeError("SGI_DATABASE_URL is required")
    parsed = urlsplit(dsn)
    if parsed.hostname != EXPECTED_HOST or parsed.port != EXPECTED_PORT:
        raise RuntimeError("SGI_DATABASE_URL must target 127.0.0.1:5432")
    if unquote(parsed.path.lstrip("/")) != EXPECTED_DATABASE:
        raise RuntimeError("SGI_DATABASE_URL must target sgi_e2e_local")
    if unquote(parsed.username or "") != "sgi":
        raise RuntimeError("SGI_DATABASE_URL must use user sgi")
    return dsn


def validate_manifest_path(path: Path) -> Path:
    root = Path.cwd().resolve()
    resolved = path if path.is_absolute() else root / path
    resolved = resolved.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise RuntimeError("manifest path must remain inside the worktree") from exc
    if resolved.suffix.lower() != ".json":
        raise RuntimeError("manifest path must end in .json")
    return resolved


def ident(run_id: str, suffix: str) -> str:
    return f"{run_id}-{suffix}"


def namespace_is_free(cursor: psycopg.Cursor, run_id: str) -> None:
    checks = (
        ("sgi_user_accounts", ("user_id", "email", "name")),
        ("sgi_courses", ("course_id", "name", "code")),
        ("sgi_curriculum_grades", ("grade_id", "name")),
        ("sgi_academic_activities", ("activity_id", "name", "description")),
        ("sgi_academic_activity_versions", ("activity_version_id", "activity_id")),
        ("sgi_academic_bindings", ("binding_id", "enrollment_raw", "derivation_rule")),
        ("sgi_curriculum_grade_successions", ("succession_id", "source_reference")),
        ("sgi_curriculum_migration_requests", ("request_id", "justification")),
        ("sgi_academic_submissions", ("submission_id", "observations", "decision_reason")),
    )
    needle = f"%{run_id}%"
    for table, columns in checks:
        predicate = " OR ".join(f"CAST({column} AS text) LIKE %s" for column in columns)
        cursor.execute(f"SELECT EXISTS (SELECT 1 FROM {table} WHERE {predicate})", (needle,) * len(columns))
        if cursor.fetchone()[0]:
            raise RuntimeError(f"run_id namespace is not free in {table}")


def insert_audit(cursor: psycopg.Cursor, *, event_id: str, action: str, detail: str, entity_type: str, entity_id: str, course_id: str | None, run_id: str, now: datetime) -> None:
    cursor.execute(
        """
        INSERT INTO sgi_audit_events (
            event_id, actor_kind, actor_user_id, occurred_at, action_type, detail,
            entity_type, entity_id, course_id, result, correlation_id
        ) VALUES (%s, 'SYSTEM', NULL, %s, %s, %s, %s, %s, %s, 'SUCCESS', %s)
        """,
        (event_id, now, action, detail, entity_type, entity_id, course_id, run_id),
    )


def insert_account(cursor: psycopg.Cursor, *, run_id: str, scenario_name: str, role: str, profile: str, capabilities: tuple[str, ...], hasher: ScryptPasswordHasher, now: datetime) -> dict[str, str]:
    role_slug = role.replace("_", "-")
    account_id = ident(run_id, f"account-{scenario_name}-{role_slug}")
    domain = "id.uff.br" if role.startswith("student") else "example.invalid"
    email = f"e2e-p0-{run_id}-{scenario_name}-{role_slug}@{domain}"
    password = f"E2E-{run_id}-{scenario_name}-{role_slug}-2026!"
    password_hash = hasher.hash_password(password)
    cursor.execute(
        """
        INSERT INTO sgi_user_accounts (
            user_id, name, email, profile, password_hash, status, active, created_at, updated_at
        ) VALUES (%s,%s,%s,%s,%s,'ATIVA',TRUE,%s,%s)
        """,
        (account_id, f"G3.4-C {scenario_name} {role_slug}", email, profile, password_hash, now, now),
    )
    if profile in {"ADMINISTRADOR", "VALIDADOR"}:
        cursor.execute(
            "INSERT INTO sgi_user_privilege_states (user_id, version, updated_at) VALUES (%s,1,%s)",
            (account_id, now),
        )
    for capability in capabilities:
        cursor.execute(
            """
            INSERT INTO sgi_user_capability_grants (
                user_id, capability, active, granted_at, revoked_at, updated_at
            ) VALUES (%s,%s,TRUE,%s,NULL,%s)
            """,
            (account_id, capability, now, now),
        )
    if profile == "ALUNO":
        cursor.execute(
            """
            INSERT INTO sgi_account_identity_states (
                user_id, email_normalized, confirmation_state, identity_version,
                is_legacy, activation_environment_id, confirmed_at, created_at, updated_at
            ) VALUES (%s,%s,'CONFIRMADO',1,FALSE,NULL,%s,%s,%s)
            """,
            (account_id, email, now, now, now),
        )
    if profile in {"ADMINISTRADOR", "VALIDADOR"}:
        insert_audit(
            cursor,
            event_id=ident(run_id, f"audit-account-{scenario_name}-{role_slug}"),
            action="PRIVILEGED_ACCOUNT_PROVISIONED",
            detail=f"entity=user_account;user_id={account_id};profile={profile};operation=PROVISIONED",
            entity_type="user_account",
            entity_id=account_id,
            course_id=None,
            run_id=run_id,
            now=now,
        )
        for index, capability in enumerate(capabilities):
            insert_audit(
                cursor,
                event_id=ident(run_id, f"audit-grant-{scenario_name}-{role_slug}-{index}"),
                action="CAPABILITY_GRANTED",
                detail=f"entity=user_privilege;kind=CAPABILITY;capability={capability};after=ACTIVE;origin=ADMINISTRATIVE_PROVISIONING;result=SUCCESS",
                entity_type="user_privilege",
                entity_id=account_id,
                course_id=None,
                run_id=run_id,
                now=now,
            )
    return {"id": account_id, "email": email}


def insert_catalog(cursor: psycopg.Cursor, *, run_id: str, admin_id: str, now: datetime) -> dict[str, str]:
    course_id = ident(run_id, "course")
    origin_grade_id = ident(run_id, "origin-grade")
    target_grade_id = ident(run_id, "target-grade")
    cursor.execute(
        """
        INSERT INTO sgi_courses (
            course_id,name,code,active,created_at,updated_at,administrative_status,version,created_by,updated_by
        ) VALUES (%s,%s,%s,TRUE,%s,%s,'ACTIVE',1,%s,%s)
        """,
        (course_id, "Curso E2E P0", f"E2E-{run_id}", now, now, admin_id, admin_id),
    )
    for grade_id, label in ((origin_grade_id, "origem"), (target_grade_id, "destino")):
        cursor.execute(
            """
            INSERT INTO sgi_curriculum_grades (
                grade_id,course_id,name,active,admission_year_start,admission_year_end,
                created_at,updated_at,administrative_status,version,created_by,updated_by
            ) VALUES (%s,%s,%s,TRUE,2020,2030,%s,%s,'ACTIVE',1,%s,%s)
            """,
            (grade_id, course_id, f"Grade E2E P0 {label}", now, now, admin_id, admin_id),
        )
    insert_audit(
        cursor,
        event_id=ident(run_id, "audit-course-created"),
        action="E2E_FIXTURE_COURSE_CREATED",
        detail=f"entity=course;course_id={course_id};result=SUCCESS",
        entity_type="COURSE",
        entity_id=course_id,
        course_id=course_id,
        run_id=run_id,
        now=now,
    )
    for grade_id in (origin_grade_id, target_grade_id):
        insert_audit(
            cursor,
            event_id=ident(run_id, f"audit-grade-{grade_id}"),
            action="E2E_FIXTURE_GRADE_CREATED",
            detail=f"entity=grade;grade_id={grade_id};result=SUCCESS",
            entity_type="GRADE",
            entity_id=grade_id,
            course_id=course_id,
            run_id=run_id,
            now=now,
        )
    succession_id = ident(run_id, "succession")
    cursor.execute(
        """
        INSERT INTO sgi_curriculum_grade_successions (
            succession_id,course_id,source_grade_id,target_grade_id,effective_from,effective_to,
            source_reference,active,created_at,state,state_version,approved_by,approved_at
        ) VALUES (%s,%s,%s,%s,CURRENT_DATE,NULL,%s,TRUE,%s,'APPROVED',1,%s,%s)
        """,
        (succession_id, course_id, origin_grade_id, target_grade_id, f"G3.4-C {run_id}", now, admin_id, now),
    )
    cursor.execute(
        """
        INSERT INTO sgi_curriculum_grade_succession_events (
            event_id,succession_id,course_id,source_grade_id,target_grade_id,event_type,
            previous_state,new_state,snapshot,actor_user_id,state_version,occurred_at
        ) VALUES (%s,%s,%s,%s,%s,'APPROVED',NULL,'APPROVED',%s,%s,1,%s)
        """,
        (ident(run_id, "succession-event"), succession_id, course_id, origin_grade_id, target_grade_id,
         Jsonb({"run_id": run_id, "state": "APPROVED", "source_grade_id": origin_grade_id, "target_grade_id": target_grade_id}), admin_id, now),
    )
    return {"course_id": course_id, "origin_grade_id": origin_grade_id, "target_grade_id": target_grade_id, "succession_id": succession_id}


def version_content(activity_id: str, activity_name: str, effective_from: datetime, item_name: str, with_rule: bool) -> dict[str, object]:
    rules = [{"rule_kind": "MAX_HOURS", "rule_content": {"limit_hours": 20}}] if with_rule else []
    return {
        "schema_version": 1,
        "activity": {"activity_id": activity_id, "name": activity_name, "required_hours": 40},
        "validity": {"effective_from": effective_from.isoformat(), "effective_to": None},
        "items": [{"name": item_name, "description": "Fixture sintética G3.4-C", "taxonomy_id": None, "rules": rules}],
        "global_rules": [],
    }


def insert_activity(cursor: psycopg.Cursor, *, run_id: str, course_id: str, grade_id: str, admin_id: str, now: datetime, kind: str) -> tuple[str, str, str | None]:
    activity_id = ident(run_id, f"activity-{kind}")
    activity_name = f"AC E2E P0 {kind} · {run_id}"
    cursor.execute(
        """
        INSERT INTO sgi_academic_activities (
            activity_id,course_id,grade_id,name,description,required_hours,state,created_by,
            created_at,updated_at,version,approved_by,approved_at
        ) VALUES (%s,%s,%s,%s,%s,40,'ACTIVE',%s,%s,%s,2,%s,%s)
        """,
        (activity_id, course_id, grade_id, activity_name, "Fixture sintética para E2E P0", admin_id, now, now, admin_id, now),
    )
    active_version_id = ident(run_id, f"version-{kind}-active")
    effective_from = datetime(2025, 1, 1, tzinfo=UTC)
    active_content = version_content(activity_id, activity_name, effective_from, f"Item {kind} ACTIVE", False)
    if kind == "val01":
        active_content["global_rules"] = [{"rule_kind": "TOTAL_HOURS", "rule_content": {"limit_hours": 40}}]
    cursor.execute(
        """
        INSERT INTO sgi_academic_activity_versions (
            activity_version_id,activity_id,version_number,status,checksum,canonical_content,
            effective_from,effective_to,authored_by,authored_at,state_version
        ) VALUES (%s,%s,1,'ACTIVE',%s,%s,%s,NULL,%s,%s,2)
        """,
        (active_version_id, activity_id, academic_activity_checksum(active_content), Jsonb(active_content), effective_from, admin_id, now),
    )
    active_item_id = ident(run_id, f"item-{kind}-active")
    cursor.execute(
        "INSERT INTO sgi_academic_activity_items (item_id,activity_version_id,taxonomy_id,name,description,created_at) VALUES (%s,%s,NULL,%s,%s,%s)",
        (active_item_id, active_version_id, f"Item {kind} ACTIVE", "Fixture sintética G3.4-C", now),
    )
    for global_index, rule in enumerate(active_content["global_rules"]):
        cursor.execute(
            "INSERT INTO sgi_academic_activity_global_rules (global_rule_id,activity_version_id,rule_kind,rule_content,created_at) VALUES (%s,%s,%s,%s,%s)",
            (ident(run_id, f"global-rule-{kind}-{global_index}"), active_version_id, rule["rule_kind"], Jsonb(rule["rule_content"]), now),
        )
    draft_version_id: str | None = None
    if kind == "draft":
        draft_version_id = ident(run_id, "version-draft")
        draft_content = version_content(activity_id, activity_name, effective_from, "Item DRAFT E2E P0", True)
        cursor.execute(
            """
            INSERT INTO sgi_academic_activity_versions (
                activity_version_id,activity_id,version_number,status,checksum,canonical_content,
                effective_from,effective_to,authored_by,authored_at,state_version
            ) VALUES (%s,%s,2,'DRAFT',%s,%s,%s,NULL,%s,%s,1)
            """,
            (draft_version_id, activity_id, academic_activity_checksum(draft_content), Jsonb(draft_content), effective_from, admin_id, now),
        )
        draft_item_id = ident(run_id, "item-draft")
        draft_rule_id = ident(run_id, "rule-draft")
        cursor.execute(
            "INSERT INTO sgi_academic_activity_items (item_id,activity_version_id,taxonomy_id,name,description,created_at) VALUES (%s,%s,NULL,%s,%s,%s)",
            (draft_item_id, draft_version_id, "Item DRAFT E2E P0", "Fixture sintética G3.4-C", now),
        )
        cursor.execute(
            "INSERT INTO sgi_academic_activity_rules (activity_rule_id,item_id,rule_kind,rule_content,created_at) VALUES (%s,%s,'MAX_HOURS',%s,%s)",
            (draft_rule_id, draft_item_id, Jsonb({"limit_hours": 20}), now),
        )
    insert_audit(
        cursor,
        event_id=ident(run_id, f"audit-activity-{kind}"),
        action="E2E_FIXTURE_ACTIVITY_CREATED",
        detail=f"entity=activity;activity_id={activity_id};result=SUCCESS",
        entity_type="ACTIVITY",
        entity_id=activity_id,
        course_id=course_id,
        run_id=run_id,
        now=now,
    )
    return activity_id, active_version_id, draft_version_id


def insert_delegation(cursor: psycopg.Cursor, *, run_id: str, scenario_name: str, validator_id: str, course_id: str, now: datetime) -> str:
    delegation_id = ident(run_id, f"delegation-{scenario_name}")
    cursor.execute(
        """
        INSERT INTO sgi_validator_courses (
            assignment_id,user_id,course_id,can_parameterize_rules,active,created_at,updated_at,valid_from,valid_to
        ) VALUES (%s,%s,%s,TRUE,TRUE,%s,%s,%s,NULL)
        """,
        (delegation_id, validator_id, course_id, now, now, now),
    )
    return delegation_id


def binding_snapshot(binding_id: str, student_id: str, enrollment: str, status: str, derivation_status: str, course_id: str | None, grade_id: str | None, validator_id: str | None) -> dict[str, object]:
    return {
        "binding_id": binding_id,
        "student_user_id": student_id,
        "enrollment_raw": enrollment,
        "status": status,
        "derivation_status": derivation_status,
        "derivation_rule": "RAW_ONLY_NO_KNOWN_INSTITUTIONAL_LAYOUT_V1" if status == "PENDING_CONFIRMATION" else "SYNTHETIC_CONFIRMED_BINDING_V1",
        "derived_data": {"synthetic": True, "run_id": enrollment.split("-")[1] if "-" in enrollment else "fixture"},
        "course_id": course_id,
        "initial_grade_id": grade_id,
        "current_grade_id": grade_id,
        "confirmed_by": validator_id,
    }


def insert_binding(cursor: psycopg.Cursor, *, run_id: str, scenario_name: str, student_id: str, validator_id: str, course_id: str | None, grade_id: str | None, status: str, now: datetime) -> str:
    binding_id = ident(run_id, f"binding-{scenario_name}")
    enrollment = f"E2E-{run_id}-{scenario_name}-A-RAW"
    derivation_status = "INDETERMINATE" if status == "PENDING_CONFIRMATION" else "PARTIAL"
    derivation_rule = "RAW_ONLY_NO_KNOWN_INSTITUTIONAL_LAYOUT_V1" if status == "PENDING_CONFIRMATION" else "SYNTHETIC_CONFIRMED_BINDING_V1"
    cursor.execute(
        """
        INSERT INTO sgi_academic_bindings (
            binding_id,student_user_id,enrollment_raw,status,derivation_status,derivation_rule,derived_data,
            course_id,initial_grade_id,current_grade_id,confirmed_by,confirmed_at,state_version,created_at,updated_at
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s,%s)
        """,
        (binding_id, student_id, enrollment, status, derivation_status, derivation_rule, Jsonb({"synthetic": True, "run_id": run_id}), course_id, grade_id, grade_id, validator_id if status == "CONFIRMED" else None, now if status == "CONFIRMED" else None, now, now),
    )
    cursor.execute(
        """
        INSERT INTO sgi_academic_binding_events (
            event_id,binding_id,event_type,status,snapshot,actor_user_id,state_version,occurred_at
        ) VALUES (%s,%s,%s,%s,%s,%s,1,%s)
        """,
        (ident(run_id, f"binding-event-{scenario_name}"), binding_id, "SUBMITTED" if status == "PENDING_CONFIRMATION" else "CONFIRMED", status, Jsonb(binding_snapshot(binding_id, student_id, enrollment, status, derivation_status, course_id, grade_id, validator_id if status == "CONFIRMED" else None)), validator_id, now),
    )
    return binding_id


def insert_migration(cursor: psycopg.Cursor, *, run_id: str, student_id: str, validator_id: str, binding_id: str, course_id: str, origin_grade_id: str, target_grade_id: str, now: datetime) -> str:
    request_id = ident(run_id, "migration-alu02")
    cursor.execute(
        """
        INSERT INTO sgi_curriculum_migration_requests (
            request_id,binding_id,student_user_id,course_id,source_grade_id,target_grade_id,state,
            justification,student_complement,requested_by,requested_at,decided_by,decided_at,
            decision_justification,state_version,created_at,updated_at
        ) VALUES (%s,%s,%s,%s,%s,%s,'REQUESTED',%s,NULL,%s,%s,NULL,NULL,NULL,1,%s,%s)
        """,
        (request_id, binding_id, student_id, course_id, origin_grade_id, target_grade_id, "Solicitação sintética G3.4-C.", student_id, now, now, now),
    )
    cursor.execute(
        """
        INSERT INTO sgi_curriculum_migration_events (
            event_id,request_id,event_type,state,snapshot,actor_user_id,state_version,occurred_at
        ) VALUES (%s,%s,'REQUESTED','REQUESTED',%s,%s,1,%s)
        """,
        (ident(run_id, "migration-event-alu02"), request_id, Jsonb({"request_id": request_id, "binding_id": binding_id, "state": "REQUESTED", "run_id": run_id}), student_id, now),
    )
    return request_id


def insert_submission(cursor: psycopg.Cursor, *, run_id: str, label: str, student_id: str, validator_id: str, binding_id: str, course_id: str, grade_id: str, activity_id: str, version_id: str, status: str, now: datetime) -> str:
    submission_id = ident(run_id, f"submission-{label}")
    declared_hours = 10 if label == "val03" else 8
    form_data = {
        "activity_title": f"AC E2E P0 {label}",
        "declared_hours": declared_hours,
        "realization_month": 10,
        "realization_year": 2026,
        "reference_semester": "2026.2",
        "institution": "Instituição sintética E2E P0",
        "proof_type": "Comprovante sintético",
    }
    submitted_at = now
    cursor.execute(
        """
        INSERT INTO sgi_academic_submissions (
            submission_id,student_user_id,binding_id,course_id,grade_id,activity_id,activity_version_id,
            form_data,observations,status,state_version,created_at,updated_at,submitted_at,decided_at,recognized_hours,decision_reason
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL,0,%s)
        """,
        (submission_id, student_id, binding_id, course_id, grade_id, activity_id, version_id, Jsonb(form_data), "Fixture sintética G3.4-C", status, 1 if status == "SUBMITTED" else 3, now, now, submitted_at, "Complemento sintético pendente." if status == "NEEDS_INFORMATION" else None),
    )
    events = [("CREATED", None, "DRAFT", 1, student_id), ("SUBMITTED", "DRAFT", "SUBMITTED", 2, student_id)]
    if status == "NEEDS_INFORMATION":
        events.extend([("UNDER_REVIEW", "SUBMITTED", "UNDER_REVIEW", 3, validator_id), ("NEEDS_INFORMATION", "UNDER_REVIEW", "NEEDS_INFORMATION", 4, validator_id)])
        cursor.execute("UPDATE sgi_academic_submissions SET state_version=4 WHERE submission_id=%s", (submission_id,))
    for index, (event_type, previous_status, new_status, state_version, actor_id) in enumerate(events):
        cursor.execute(
            """
            INSERT INTO sgi_academic_submission_events (
                event_id,submission_id,event_type,previous_status,new_status,actor_user_id,reason,state_version,occurred_at
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """,
            (ident(run_id, f"submission-event-{label}-{index}"), submission_id, event_type, previous_status, new_status, actor_id, "Fixture sintética G3.4-C" if event_type != "CREATED" else None, state_version, now),
        )
    if status == "NEEDS_INFORMATION":
        request_id = ident(run_id, "complement-alu04")
        cursor.execute(
            """
            INSERT INTO sgi_academic_submission_complement_requests (
                request_id,submission_id,requested_by,requested_at,requested_form_fields,request_evidence,
                request_observations,instruction,round_number
            ) VALUES (%s,%s,%s,%s,%s,FALSE,FALSE,%s,1)
            """,
            (request_id, submission_id, validator_id, now, Jsonb(["institution"]), "Atualize a instituição responsável."),
        )
    return submission_id


def persisted_id(cursor: psycopg.Cursor, *, table: str, column: str, value: str) -> str:
    cursor.execute(f"SELECT {column} FROM {table} WHERE {column}=%s", (value,))
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError(f"persisted fixture row missing: {table}.{column}")
    return str(row[0])


def reread_persisted_refs(dsn: str, *, run_id: str, accounts: dict[str, dict[str, str]], catalog: dict[str, str], active_activity_id: str, active_version_id: str, val01_activity_id: str, val01_version_id: str, draft_activity_id: str, draft_version_id: str, delegations: dict[str, str], binding_a_id: str, binding_b_id: str, binding_c_id: str, migration_id: str, submission_val03_id: str, submission_alu04_id: str) -> tuple[dict[str, str], str, str, str, str, str, str, dict[str, str], str, str, str, str, str, str]:
    with psycopg.connect(dsn) as connection:
        with connection.cursor() as cursor:
            for account in accounts.values():
                cursor.execute("SELECT user_id,email FROM sgi_user_accounts WHERE user_id=%s", (account["id"],))
                row = cursor.fetchone()
                if row is None:
                    raise RuntimeError("persisted fixture account was not found after commit")
                account["id"], account["email"] = str(row[0]), str(row[1])
            for key in ("course_id", "origin_grade_id", "target_grade_id", "succession_id"):
                catalog[key] = persisted_id(cursor, table="sgi_courses" if key == "course_id" else "sgi_curriculum_grades" if key.endswith("grade_id") else "sgi_curriculum_grade_successions", column="course_id" if key == "course_id" else "grade_id" if key.endswith("grade_id") else "succession_id", value=catalog[key])
            active_activity_id = persisted_id(cursor, table="sgi_academic_activities", column="activity_id", value=active_activity_id)
            active_version_id = persisted_id(cursor, table="sgi_academic_activity_versions", column="activity_version_id", value=active_version_id)
            val01_activity_id = persisted_id(cursor, table="sgi_academic_activities", column="activity_id", value=val01_activity_id)
            val01_version_id = persisted_id(cursor, table="sgi_academic_activity_versions", column="activity_version_id", value=val01_version_id)
            draft_activity_id = persisted_id(cursor, table="sgi_academic_activities", column="activity_id", value=draft_activity_id)
            draft_version_id = persisted_id(cursor, table="sgi_academic_activity_versions", column="activity_version_id", value=draft_version_id)
            for scenario_name, delegation_id in delegations.items():
                delegations[scenario_name] = persisted_id(cursor, table="sgi_validator_courses", column="assignment_id", value=delegation_id)
            binding_a_id = persisted_id(cursor, table="sgi_academic_bindings", column="binding_id", value=binding_a_id)
            binding_b_id = persisted_id(cursor, table="sgi_academic_bindings", column="binding_id", value=binding_b_id)
            binding_c_id = persisted_id(cursor, table="sgi_academic_bindings", column="binding_id", value=binding_c_id)
            migration_id = persisted_id(cursor, table="sgi_curriculum_migration_requests", column="request_id", value=migration_id)
            submission_val03_id = persisted_id(cursor, table="sgi_academic_submissions", column="submission_id", value=submission_val03_id)
            submission_alu04_id = persisted_id(cursor, table="sgi_academic_submissions", column="submission_id", value=submission_alu04_id)
    return (catalog, active_activity_id, active_version_id, val01_activity_id, val01_version_id, draft_activity_id, draft_version_id, delegations, binding_a_id, binding_b_id, binding_c_id, migration_id, submission_val03_id, submission_alu04_id)


def prepare(run_id: str, manifest_path: Path) -> dict[str, object]:
    dsn = require_target()
    if not RUN_ID_PATTERN.fullmatch(run_id):
        raise RuntimeError("run_id contains unsupported characters or length")
    hasher = ScryptPasswordHasher()
    now = datetime.now(UTC)
    accounts: dict[str, dict[str, str]] = {}
    with psycopg.connect(dsn) as connection:
        with connection.cursor() as cursor:
            namespace_is_free(cursor, run_id)
            accounts["adm01-admin"] = insert_account(cursor, run_id=run_id, scenario_name="adm01", role="admin", profile="ADMINISTRADOR", capabilities=default_capability_values(UserProfile.ADMINISTRADOR), hasher=hasher, now=now)
            for scenario_name in ("val01", "val02", "alu01", "alu02", "val03"):
                accounts[f"{scenario_name}-validator-a"] = insert_account(cursor, run_id=run_id, scenario_name=scenario_name, role="validator_a", profile="VALIDADOR", capabilities=default_capability_values(UserProfile.VALIDADOR), hasher=hasher, now=now)
            for scenario_name, role in (("alu01", "student_a"), ("alu02", "student_b"), ("alu03", "student_c"), ("val03", "student_c"), ("alu04", "student_c")):
                accounts[f"{scenario_name}-{role}"] = insert_account(cursor, run_id=run_id, scenario_name=scenario_name, role=role, profile="ALUNO", capabilities=default_capability_values(UserProfile.ALUNO), hasher=hasher, now=now)
            catalog = insert_catalog(cursor, run_id=run_id, admin_id=accounts["adm01-admin"]["id"], now=now)
            active_activity_id, active_version_id, _ = insert_activity(cursor, run_id=run_id, course_id=catalog["course_id"], grade_id=catalog["target_grade_id"], admin_id=accounts["adm01-admin"]["id"], now=now, kind="active")
            val01_activity_id, val01_version_id, _ = insert_activity(cursor, run_id=run_id, course_id=catalog["course_id"], grade_id=catalog["target_grade_id"], admin_id=accounts["adm01-admin"]["id"], now=now, kind="val01")
            draft_activity_id, _, draft_version_id = insert_activity(cursor, run_id=run_id, course_id=catalog["course_id"], grade_id=catalog["target_grade_id"], admin_id=accounts["adm01-admin"]["id"], now=now, kind="draft")
            delegations: dict[str, str] = {}
            for scenario_name in ("val01", "val02", "alu01", "alu02", "val03"):
                delegations[scenario_name] = insert_delegation(cursor, run_id=run_id, scenario_name=scenario_name, validator_id=accounts[f"{scenario_name}-validator-a"]["id"], course_id=catalog["course_id"], now=now)
            binding_a_id = insert_binding(cursor, run_id=run_id, scenario_name="alu01", student_id=accounts["alu01-student_a"]["id"], validator_id=accounts["alu01-validator-a"]["id"], course_id=None, grade_id=None, status="PENDING_CONFIRMATION", now=now)
            binding_b_id = insert_binding(cursor, run_id=run_id, scenario_name="alu02", student_id=accounts["alu02-student_b"]["id"], validator_id=accounts["alu02-validator-a"]["id"], course_id=catalog["course_id"], grade_id=catalog["origin_grade_id"], status="CONFIRMED", now=now)
            binding_c_id = insert_binding(cursor, run_id=run_id, scenario_name="alu03", student_id=accounts["alu03-student_c"]["id"], validator_id=accounts["val01-validator-a"]["id"], course_id=catalog["course_id"], grade_id=catalog["target_grade_id"], status="CONFIRMED", now=now)
            migration_id = insert_migration(cursor, run_id=run_id, student_id=accounts["alu02-student_b"]["id"], validator_id=accounts["alu02-validator-a"]["id"], binding_id=binding_b_id, course_id=catalog["course_id"], origin_grade_id=catalog["origin_grade_id"], target_grade_id=catalog["target_grade_id"], now=now)
            val03_binding_id = insert_binding(cursor, run_id=run_id, scenario_name="val03", student_id=accounts["val03-student_c"]["id"], validator_id=accounts["val03-validator-a"]["id"], course_id=catalog["course_id"], grade_id=catalog["target_grade_id"], status="CONFIRMED", now=now)
            alu04_binding_id = insert_binding(cursor, run_id=run_id, scenario_name="alu04", student_id=accounts["alu04-student_c"]["id"], validator_id=accounts["val03-validator-a"]["id"], course_id=catalog["course_id"], grade_id=catalog["target_grade_id"], status="CONFIRMED", now=now)
            submission_val03_id = insert_submission(cursor, run_id=run_id, label="val03", student_id=accounts["val03-student_c"]["id"], validator_id=accounts["val03-validator-a"]["id"], binding_id=val03_binding_id, course_id=catalog["course_id"], grade_id=catalog["target_grade_id"], activity_id=active_activity_id, version_id=active_version_id, status="SUBMITTED", now=now)
            submission_alu04_id = insert_submission(cursor, run_id=run_id, label="alu04", student_id=accounts["alu04-student_c"]["id"], validator_id=accounts["val03-validator-a"]["id"], binding_id=alu04_binding_id, course_id=catalog["course_id"], grade_id=catalog["target_grade_id"], activity_id=active_activity_id, version_id=active_version_id, status="NEEDS_INFORMATION", now=now)
        connection.commit()

    (
        catalog,
        active_activity_id,
        active_version_id,
        val01_activity_id,
        val01_version_id,
        draft_activity_id,
        draft_version_id,
        delegations,
        binding_a_id,
        binding_b_id,
        binding_c_id,
        migration_id,
        submission_val03_id,
        submission_alu04_id,
    ) = reread_persisted_refs(
        dsn,
        run_id=run_id,
        accounts=accounts,
        catalog=catalog,
        active_activity_id=active_activity_id,
        active_version_id=active_version_id,
        val01_activity_id=val01_activity_id,
        val01_version_id=val01_version_id,
        draft_activity_id=draft_activity_id,
        draft_version_id=draft_version_id,
        delegations=delegations,
        binding_a_id=binding_a_id,
        binding_b_id=binding_b_id,
        binding_c_id=binding_c_id,
        migration_id=migration_id,
        submission_val03_id=submission_val03_id,
        submission_alu04_id=submission_alu04_id,
    )

    manifest = {
        "run_id": run_id,
        "scenarios": {
            "adm01": {"course_id": catalog["course_id"], "origin_grade_id": catalog["origin_grade_id"], "target_grade_id": catalog["target_grade_id"], "draft_activity_id": draft_activity_id, "active_activity_id": active_activity_id, "draft_version_id": draft_version_id, "active_version_id": active_version_id, "delegation_id": "", "binding_a_id": "", "binding_b_id": "", "binding_c_id": "", "migration_id": "", "submission_val03_id": None, "submission_alu04_id": None, "account_ids": {"admin": accounts["adm01-admin"]["id"]}, "account_emails": {"admin": accounts["adm01-admin"]["email"]}},
            "val01": {"course_id": catalog["course_id"], "origin_grade_id": catalog["origin_grade_id"], "target_grade_id": catalog["target_grade_id"], "draft_activity_id": draft_activity_id, "active_activity_id": val01_activity_id, "draft_version_id": draft_version_id, "active_version_id": val01_version_id, "delegation_id": delegations["val01"], "binding_a_id": "", "binding_b_id": "", "binding_c_id": "", "migration_id": "", "submission_val03_id": None, "submission_alu04_id": None, "account_ids": {"validator_a": accounts["val01-validator-a"]["id"]}, "account_emails": {"validator_a": accounts["val01-validator-a"]["email"]}},
            "val02": {"course_id": catalog["course_id"], "origin_grade_id": catalog["origin_grade_id"], "target_grade_id": catalog["target_grade_id"], "draft_activity_id": draft_activity_id, "active_activity_id": active_activity_id, "draft_version_id": draft_version_id, "active_version_id": active_version_id, "delegation_id": delegations["val02"], "binding_a_id": "", "binding_b_id": "", "binding_c_id": "", "migration_id": "", "submission_val03_id": None, "submission_alu04_id": None, "account_ids": {"validator_a": accounts["val02-validator-a"]["id"]}, "account_emails": {"validator_a": accounts["val02-validator-a"]["email"]}},
            "alu01": {"course_id": catalog["course_id"], "origin_grade_id": catalog["origin_grade_id"], "target_grade_id": catalog["target_grade_id"], "draft_activity_id": draft_activity_id, "active_activity_id": active_activity_id, "draft_version_id": draft_version_id, "active_version_id": active_version_id, "delegation_id": delegations["alu01"], "binding_a_id": binding_a_id, "binding_b_id": "", "binding_c_id": "", "migration_id": "", "submission_val03_id": None, "submission_alu04_id": None, "account_ids": {"validator_a": accounts["alu01-validator-a"]["id"], "student_a": accounts["alu01-student_a"]["id"]}, "account_emails": {"validator_a": accounts["alu01-validator-a"]["email"], "student_a": accounts["alu01-student_a"]["email"]}},
            "alu02": {"course_id": catalog["course_id"], "origin_grade_id": catalog["origin_grade_id"], "target_grade_id": catalog["target_grade_id"], "draft_activity_id": draft_activity_id, "active_activity_id": active_activity_id, "draft_version_id": draft_version_id, "active_version_id": active_version_id, "delegation_id": delegations["alu02"], "binding_a_id": "", "binding_b_id": binding_b_id, "binding_c_id": "", "migration_id": migration_id, "submission_val03_id": None, "submission_alu04_id": None, "account_ids": {"validator_a": accounts["alu02-validator-a"]["id"], "student_b": accounts["alu02-student_b"]["id"]}, "account_emails": {"validator_a": accounts["alu02-validator-a"]["email"], "student_b": accounts["alu02-student_b"]["email"]}},
            "alu03": {"course_id": catalog["course_id"], "origin_grade_id": catalog["origin_grade_id"], "target_grade_id": catalog["target_grade_id"], "draft_activity_id": draft_activity_id, "active_activity_id": active_activity_id, "draft_version_id": draft_version_id, "active_version_id": active_version_id, "delegation_id": "", "binding_a_id": "", "binding_b_id": "", "binding_c_id": binding_c_id, "migration_id": "", "submission_val03_id": None, "submission_alu04_id": None, "account_ids": {"student_c": accounts["alu03-student_c"]["id"]}, "account_emails": {"student_c": accounts["alu03-student_c"]["email"]}},
            "val03": {"course_id": catalog["course_id"], "origin_grade_id": catalog["origin_grade_id"], "target_grade_id": catalog["target_grade_id"], "draft_activity_id": draft_activity_id, "active_activity_id": active_activity_id, "draft_version_id": draft_version_id, "active_version_id": active_version_id, "delegation_id": delegations["val03"], "binding_a_id": "", "binding_b_id": "", "binding_c_id": "", "migration_id": "", "submission_val03_id": submission_val03_id, "submission_alu04_id": None, "account_ids": {"validator_a": accounts["val03-validator-a"]["id"], "student_c": accounts["val03-student_c"]["id"]}, "account_emails": {"validator_a": accounts["val03-validator-a"]["email"], "student_c": accounts["val03-student_c"]["email"]}},
            "alu04": {"course_id": catalog["course_id"], "origin_grade_id": catalog["origin_grade_id"], "target_grade_id": catalog["target_grade_id"], "draft_activity_id": draft_activity_id, "active_activity_id": active_activity_id, "draft_version_id": draft_version_id, "active_version_id": active_version_id, "delegation_id": "", "binding_a_id": "", "binding_b_id": "", "binding_c_id": "", "migration_id": "", "submission_val03_id": None, "submission_alu04_id": submission_alu04_id, "account_ids": {"student_c": accounts["alu04-student_c"]["id"]}, "account_emails": {"student_c": accounts["alu04-student_c"]["email"]}},
        },
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> int:
    args = parse_args()
    manifest_path = validate_manifest_path(args.manifest_path)
    manifest = prepare(args.run_id, manifest_path)
    print(json.dumps({"run_id": manifest["run_id"], "manifest_path": str(manifest_path), "scenario_count": len(manifest["scenarios"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
