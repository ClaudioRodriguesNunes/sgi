from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

import psycopg


EXPECTED_DATABASE = "sgi_e2e_local"
EXPECTED_HOST = "127.0.0.1"
EXPECTED_PORT = 5432
SCENARIOS = ("adm01", "val01", "val02", "alu01", "alu02", "alu03", "val03", "alu04")
SCENARIO_FIELDS = {
    "course_id", "origin_grade_id", "target_grade_id", "draft_activity_id",
    "active_activity_id", "draft_version_id", "active_version_id", "delegation_id",
    "binding_a_id", "binding_b_id", "binding_c_id", "migration_id",
    "submission_val03_id", "submission_alu04_id", "account_ids", "account_emails",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate persisted SGI G3.4-C P0 fixture manifest.")
    parser.add_argument("manifest", type=Path)
    return parser.parse_args()


def require_target() -> str:
    if os.getenv("SGI_E2E_TARGET_CONFIRMED") != "1" or os.getenv("SGI_E2E_DATABASE_NAME") != EXPECTED_DATABASE:
        raise RuntimeError("synthetic target flags are not confirmed")
    dsn = os.getenv("SGI_DATABASE_URL")
    if not dsn:
        raise RuntimeError("SGI_DATABASE_URL is absent")
    parsed = urlsplit(dsn)
    if parsed.hostname != EXPECTED_HOST or parsed.port != EXPECTED_PORT or unquote(parsed.path.lstrip("/")) != EXPECTED_DATABASE or unquote(parsed.username or "") != "sgi":
        raise RuntimeError("DSN target is not 127.0.0.1:5432/sgi_e2e_local as user sgi")
    return dsn


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def fetch_one(cursor: psycopg.Cursor, query: str, params: tuple[object, ...]) -> tuple[object, ...]:
    cursor.execute(query, params)
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError("manifest reference not found in persisted database")
    return tuple(row)


def main() -> int:
    manifest_path = parse_args().manifest.resolve()
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    expect(isinstance(payload, dict), "manifest root must be an object")
    run_id = payload.get("run_id")
    expect(isinstance(run_id, str) and re.fullmatch(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,63}$", run_id) is not None, "invalid run_id")
    scenarios = payload.get("scenarios")
    expect(isinstance(scenarios, dict) and set(scenarios) == set(SCENARIOS), "manifest must contain exactly the eight P0 scenarios")
    for scenario_name in SCENARIOS:
        scenario = scenarios[scenario_name]
        expect(isinstance(scenario, dict) and set(scenario) == SCENARIO_FIELDS, f"invalid keys for {scenario_name}")
        for field in SCENARIO_FIELDS - {"account_ids", "account_emails", "submission_val03_id", "submission_alu04_id"}:
            expect(isinstance(scenario[field], str), f"{scenario_name}.{field} must be a string")
        for field in ("course_id", "origin_grade_id", "target_grade_id", "draft_activity_id", "active_activity_id", "draft_version_id", "active_version_id"):
            expect(bool(scenario[field]), f"{scenario_name}.{field} must be non-empty")
        for field in ("submission_val03_id", "submission_alu04_id"):
            expect(scenario[field] is None or (isinstance(scenario[field], str) and bool(scenario[field])), f"{scenario_name}.{field} must be string or null")
        expect(isinstance(scenario["account_ids"], dict) and isinstance(scenario["account_emails"], dict), f"{scenario_name} account maps must be objects")
        expect(set(scenario["account_ids"]) == set(scenario["account_emails"]), f"{scenario_name} account maps disagree")

    dsn = require_target()
    with psycopg.connect(dsn) as connection:
        with connection.cursor() as cursor:
            account_ids: set[str] = set()
            for scenario_name in SCENARIOS:
                scenario = scenarios[scenario_name]
                for role, account_id in scenario["account_ids"].items():
                    expect(account_id not in account_ids, f"account id reused across scenario namespaces: {scenario_name}/{role}")
                    account_ids.add(account_id)
                    row = fetch_one(cursor, "SELECT user_id,email,profile,status,active FROM sgi_user_accounts WHERE user_id=%s", (account_id,))
                    expect(row[0] == account_id and row[1] == scenario["account_emails"][role] and row[3] == "ATIVA" and row[4] is True, f"account mismatch for {scenario_name}/{role}")
            common = scenarios["adm01"]
            fetch_one(cursor, "SELECT course_id FROM sgi_courses WHERE course_id=%s AND active AND administrative_status='ACTIVE'", (common["course_id"],))
            for grade_id in (common["origin_grade_id"], common["target_grade_id"]):
                fetch_one(cursor, "SELECT grade_id FROM sgi_curriculum_grades WHERE grade_id=%s AND course_id=%s AND active AND administrative_status='ACTIVE'", (grade_id, common["course_id"]))
            fetch_one(cursor, "SELECT activity_id FROM sgi_academic_activities WHERE activity_id=%s AND course_id=%s AND grade_id=%s AND state='ACTIVE'", (common["active_activity_id"], common["course_id"], common["target_grade_id"]))
            fetch_one(cursor, "SELECT activity_version_id FROM sgi_academic_activity_versions WHERE activity_version_id=%s AND activity_id=%s AND status='ACTIVE'", (common["active_version_id"], common["active_activity_id"]))
            fetch_one(cursor, "SELECT activity_id FROM sgi_academic_activities WHERE activity_id=%s AND course_id=%s AND grade_id=%s AND state='ACTIVE'", (common["draft_activity_id"], common["course_id"], common["target_grade_id"]))
            fetch_one(cursor, "SELECT activity_version_id FROM sgi_academic_activity_versions WHERE activity_version_id=%s AND activity_id=%s AND status='DRAFT'", (common["draft_version_id"], common["draft_activity_id"]))
            val01 = scenarios["val01"]
            fetch_one(cursor, "SELECT activity_id FROM sgi_academic_activities WHERE activity_id=%s AND course_id=%s AND grade_id=%s AND state='ACTIVE'", (val01["active_activity_id"], common["course_id"], common["target_grade_id"]))
            fetch_one(cursor, "SELECT activity_version_id FROM sgi_academic_activity_versions WHERE activity_version_id=%s AND activity_id=%s AND status='ACTIVE'", (val01["active_version_id"], val01["active_activity_id"]))
            for scenario_name in ("val01", "val02", "alu01", "alu02", "val03"):
                fetch_one(cursor, "SELECT assignment_id FROM sgi_validator_courses WHERE assignment_id=%s AND course_id=%s AND active AND can_parameterize_rules", (scenarios[scenario_name]["delegation_id"], common["course_id"]))
            alu01 = scenarios["alu01"]
            fetch_one(cursor, "SELECT binding_id FROM sgi_academic_bindings WHERE binding_id=%s AND status='PENDING_CONFIRMATION' AND course_id IS NULL AND initial_grade_id IS NULL AND current_grade_id IS NULL", (alu01["binding_a_id"],))
            alu02 = scenarios["alu02"]
            fetch_one(cursor, "SELECT binding_id FROM sgi_academic_bindings WHERE binding_id=%s AND status='CONFIRMED' AND course_id=%s AND current_grade_id=%s", (alu02["binding_b_id"], common["course_id"], common["origin_grade_id"]))
            fetch_one(cursor, "SELECT request_id FROM sgi_curriculum_migration_requests WHERE request_id=%s AND binding_id=%s AND state='REQUESTED' AND source_grade_id=%s AND target_grade_id=%s", (alu02["migration_id"], alu02["binding_b_id"], common["origin_grade_id"], common["target_grade_id"]))
            alu03 = scenarios["alu03"]
            fetch_one(cursor, "SELECT binding_id FROM sgi_academic_bindings WHERE binding_id=%s AND status='CONFIRMED' AND course_id=%s AND current_grade_id=%s", (alu03["binding_c_id"], common["course_id"], common["target_grade_id"]))
            val03 = scenarios["val03"]
            fetch_one(cursor, "SELECT submission_id FROM sgi_academic_submissions WHERE submission_id=%s AND status='SUBMITTED' AND course_id=%s AND grade_id=%s AND activity_id=%s AND activity_version_id=%s", (val03["submission_val03_id"], common["course_id"], common["target_grade_id"], common["active_activity_id"], common["active_version_id"]))
            alu04 = scenarios["alu04"]
            fetch_one(cursor, "SELECT submission_id FROM sgi_academic_submissions WHERE submission_id=%s AND status='NEEDS_INFORMATION' AND course_id=%s AND grade_id=%s AND activity_id=%s AND activity_version_id=%s", (alu04["submission_alu04_id"], common["course_id"], common["target_grade_id"], common["active_activity_id"], common["active_version_id"]))
            fetch_one(cursor, "SELECT request_id FROM sgi_academic_submission_complement_requests WHERE submission_id=%s AND requested_form_fields @> %s::jsonb", (alu04["submission_alu04_id"], json.dumps(["institution"])))
    print(json.dumps({"manifest_path": str(manifest_path), "run_id": run_id, "scenarios": len(SCENARIOS), "accounts": len(account_ids), "status": "VALID"}, ensure_ascii=False))
    return 0
if __name__ == "__main__":
    raise SystemExit(main())
