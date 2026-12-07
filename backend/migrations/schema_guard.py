from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import dict_row


FINGERPRINT_ALGORITHM = "sgi-v0-sha256-v1"
EXPECTED_V0_FINGERPRINT = (
    "c6710d4dced11e965ce4b4678a5e019d3cee7ae6a1ae9d391ef9a91ba59221c8"
)
EXPECTED_SCHEMA_VERSION = "32"

V0_TABLES = frozenset(
    {
        "sgi_user_accounts",
        "sgi_password_recovery_tokens",
        "sgi_audit_events",
        "sgi_courses",
        "sgi_curriculum_grades",
        "sgi_validator_courses",
        "sgi_academic_profiles",
        "sgi_curricular_requirements",
        "sgi_activity_categories",
        "sgi_activity_subcategories",
        "sgi_curricular_rules",
        "sgi_certificate_metadata_drafts",
        "sgi_certificate_file_references",
        "sgi_submitted_certificates",
        "sgi_certificate_status_history",
        "sgi_institutional_forwardings",
        "sgi_notification_events",
    }
)

V1_TABLES = frozenset(
    {
        "sgi_academic_rule_versions",
        "sgi_certificate_recalculations",
        "sgi_certificate_revisions",
        "sgi_certificate_revision_files",
        "sgi_course_configuration_copies",
        "sgi_curriculum_migrations",
        "sgi_notification_outbox",
        "sgi_submission_deadline_policies",
        "sgi_task_queue",
        "sgi_user_capability_grants",
        "sgi_user_privilege_states",
        "sgi_academic_catalog_history",
    }
)

V16_TABLES = frozenset(
    {
        "sgi_certificate_duplicate_evidence_snapshots",
        "sgi_certificate_duplicate_assessments",
    }
)

V17_TABLES = frozenset(
    {
        "sgi_report_executions",
        "sgi_report_execution_courses",
        "sgi_report_snapshot_chunks",
        "sgi_report_exports",
        "sgi_report_export_courses",
    }
)

V21_TABLES = frozenset(
    {
        "sgi_identity_activations",
        "sgi_account_identity_states",
        "sgi_identity_challenges",
        "sgi_identity_origin_events",
        "sgi_identity_delivery_tasks",
    }
)

V22_TABLES = frozenset(
    {
        "sgi_course_reference_policies",
        "sgi_enrollment_course_code_mappings",
        "sgi_academic_activities",
        "sgi_academic_activity_versions",
        "sgi_academic_activity_taxonomies",
        "sgi_academic_activity_items",
        "sgi_academic_activity_rules",
        "sgi_academic_activity_global_rules",
        "sgi_academic_legacy_provenance",
    }
)

V24_TABLES = frozenset(
    {
        "sgi_academic_bindings",
        "sgi_academic_binding_events",
        "sgi_curriculum_grade_successions",
        "sgi_curriculum_migration_requests",
        "sgi_curriculum_migration_events",
    }
)

V25_TABLES = frozenset(
    {
        "sgi_academic_submissions",
        "sgi_academic_submission_evidence",
        "sgi_academic_submission_events",
        "sgi_academic_submission_decision_snapshots",
    }
)

V27_TABLES = frozenset(
    {
        "sgi_curriculum_grade_succession_events",
    }
)

V28_TABLES = frozenset(
    {
        "sgi_academic_submission_complement_requests",
        "sgi_academic_submission_complement_responses",
    }
)

V31_TABLES = frozenset(
    {
        "sgi_institutional_catalog_import_runs",
        "sgi_institutional_course_identities",
    }
)

V32_TABLES = frozenset({"sgi_institutional_catalog_destination_identity"})

MANAGED_TABLES = (
    V0_TABLES
    | V1_TABLES
    | V16_TABLES
    | V17_TABLES
    | V21_TABLES
    | V22_TABLES
    | V24_TABLES
    | V25_TABLES
    | V27_TABLES
    | V28_TABLES
    | V31_TABLES
    | V32_TABLES
    | {"sgi_schema_capabilities"}
)

EVIDENCE_INTEGRITY_TRIGGER = "sgi_academic_submission_evidence_links_immutable_trigger"
EVIDENCE_INTEGRITY_FUNCTION = "sgi_protect_academic_submission_evidence_links"


class SchemaStateError(RuntimeError):
    """Raised when the database is not at the application schema contract."""


@dataclass(frozen=True, slots=True)
class SchemaPreflight:
    state: str
    schema: str
    fingerprint_algorithm: str
    fingerprint: str | None
    expected_v0_fingerprint: str
    application_table_count: int
    current_version: str | None
    action: str
    safe_details: tuple[str, ...] = ()

    def as_safe_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "schema": self.schema,
            "fingerprint_algorithm": self.fingerprint_algorithm,
            "fingerprint": self.fingerprint,
            "expected_v0_fingerprint": self.expected_v0_fingerprint,
            "application_table_count": self.application_table_count,
            "current_version": self.current_version,
            "action": self.action,
            "safe_details": list(self.safe_details),
        }


def _normalize_definition(value: str | None, schema: str) -> str | None:
    if value is None:
        return None
    normalized = value.replace(f'"{schema}".', "<schema>.")
    normalized = normalized.replace(f"{schema}.", "<schema>.")
    return re.sub(r"\s+", " ", normalized).strip()


def _rows(cursor: psycopg.Cursor[dict[str, Any]]) -> list[dict[str, Any]]:
    return [dict(row) for row in cursor.fetchall()]


def _table_names(
    connection: psycopg.Connection[dict[str, Any]], schema: str
) -> tuple[str, ...]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.relname AS table_name
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s
              AND c.relkind IN ('r', 'p')
              AND c.relname LIKE 'sgi\\_%%' ESCAPE '\\'
            ORDER BY c.relname
            """,
            (schema,),
        )
        return tuple(row["table_name"] for row in cursor.fetchall())


def _safe_seed_facts(
    connection: psycopg.Connection[dict[str, Any]],
    schema: str,
    tables: set[str],
) -> dict[str, object]:
    facts: dict[str, object] = {}
    queries: tuple[tuple[str, str, tuple[str, ...]], ...] = (
        (
            "courses",
            "sgi_courses",
            ("course_id", "code", "active"),
        ),
        (
            "grades",
            "sgi_curriculum_grades",
            (
                "grade_id",
                "course_id",
                "active",
                "admission_year_start",
                "admission_year_end",
            ),
        ),
        (
            "requirements",
            "sgi_curricular_requirements",
            (
                "requirement_id",
                "grade_id",
                "nature",
                "required_hours",
                "mandatory",
                "active",
            ),
        ),
        (
            "categories",
            "sgi_activity_categories",
            (
                "course_id",
                "category_id",
                "nature",
                "active",
                "requires_manual_review",
            ),
        ),
        (
            "subcategories",
            "sgi_activity_subcategories",
            (
                "course_id",
                "category_id",
                "subcategory_id",
                "active",
            ),
        ),
        (
            "rules",
            "sgi_curricular_rules",
            (
                "rule_id",
                "course_id",
                "grade_id",
                "nature",
                "category_id",
                "subtype",
                "admission_year_start",
                "admission_year_end",
                "limit_type",
                "limit_hours",
                "limit_unit",
                "requires_formal_proof",
                "allows_unlisted",
                "active",
            ),
        ),
    )
    with connection.cursor() as cursor:
        for key, table, columns in queries:
            if table not in tables:
                continue
            statement = sql.SQL("SELECT {} FROM {}.{} ORDER BY {}").format(
                sql.SQL(", ").join(map(sql.Identifier, columns)),
                sql.Identifier(schema),
                sql.Identifier(table),
                sql.SQL(", ").join(map(sql.Identifier, columns)),
            )
            cursor.execute(statement)
            facts[key] = _rows(cursor)
    return facts


def fingerprint_payload(
    connection: psycopg.Connection[dict[str, Any]], schema: str = "public"
) -> dict[str, object]:
    tables = set(_table_names(connection, schema))
    with connection.cursor() as cursor:
        cursor.execute("SHOW server_version_num")
        version_num = str(cursor.fetchone()["server_version_num"])
        server_major = int(version_num) // 10000

        cursor.execute(
            """
            SELECT c.relname AS table_name,
                   a.attnum AS ordinal_position,
                   a.attname AS column_name,
                   pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
                   a.attnotnull AS not_null,
                   pg_get_expr(d.adbin, d.adrelid) AS default_expression
            FROM pg_attribute a
            JOIN pg_class c ON c.oid = a.attrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            LEFT JOIN pg_attrdef d
              ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE n.nspname = %s
              AND c.relkind IN ('r', 'p')
              AND c.relname LIKE 'sgi\\_%%' ESCAPE '\\'
              AND a.attnum > 0
              AND NOT a.attisdropped
            ORDER BY c.relname, a.attnum
            """,
            (schema,),
        )
        columns = _rows(cursor)
        for row in columns:
            row["default_expression"] = _normalize_definition(
                row["default_expression"], schema
            )

        cursor.execute(
            """
            SELECT c.relname AS table_name,
                   con.conname AS constraint_name,
                   con.contype AS constraint_type,
                   pg_get_constraintdef(con.oid, TRUE) AS definition
            FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s
              AND c.relname LIKE 'sgi\\_%%' ESCAPE '\\'
            ORDER BY c.relname, con.conname
            """,
            (schema,),
        )
        constraints = _rows(cursor)
        for row in constraints:
            row["definition"] = _normalize_definition(row["definition"], schema)

        cursor.execute(
            """
            SELECT tablename AS table_name,
                   indexname AS index_name,
                   indexdef AS definition
            FROM pg_indexes
            WHERE schemaname = %s
              AND tablename LIKE 'sgi\\_%%' ESCAPE '\\'
            ORDER BY tablename, indexname
            """,
            (schema,),
        )
        indexes = _rows(cursor)
        for row in indexes:
            row["definition"] = _normalize_definition(row["definition"], schema)

    return {
        "algorithm": FINGERPRINT_ALGORITHM,
        "postgres_major": server_major,
        "tables": sorted(tables),
        "columns": columns,
        "constraints": constraints,
        "indexes": indexes,
        "reference_seed": _safe_seed_facts(connection, schema, tables),
    }


def _integrity_contract_issues(
    connection: psycopg.Connection[dict[str, Any]], schema: str
) -> tuple[str, ...]:
    """Check the semantic contract of the V30 evidence-integrity objects.

    This intentionally checks catalog facts and stable source markers rather
    than a formatted DDL fingerprint. It detects removal, disablement, wrong
    table/function binding and loss of the two protected-link comparisons.
    """

    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL(
                """
                SELECT t.tgenabled,
                       t.tgtype,
                       tn.nspname AS table_schema,
                       c.relname AS table_name,
                       fn.nspname AS function_schema,
                       p.proname AS function_name,
                       p.prokind,
                       pg_get_function_identity_arguments(p.oid) AS identity_arguments,
                       pg_get_function_result(p.oid) AS function_result,
                       p.prosrc AS function_source
                FROM pg_catalog.pg_trigger t
                JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
                JOIN pg_catalog.pg_namespace tn ON tn.oid = c.relnamespace
                JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
                JOIN pg_catalog.pg_namespace fn ON fn.oid = p.pronamespace
                WHERE t.tgname = %s
                  AND NOT t.tgisinternal
                """
            ),
            (EVIDENCE_INTEGRITY_TRIGGER,),
        )
        trigger = cursor.fetchone()

    if trigger is None:
        return ("evidence_integrity_trigger_missing",)

    issues: list[str] = []
    tgtype = int(trigger["tgtype"])
    if trigger["tgenabled"] not in {"O", "A"}:
        issues.append("evidence_integrity_trigger_disabled")
    if (
        trigger["table_schema"] != schema
        or trigger["table_name"] != "sgi_academic_submission_evidence"
    ):
        issues.append("evidence_integrity_trigger_wrong_table")
    if not tgtype & 1:
        issues.append("evidence_integrity_trigger_not_row_level")
    if not tgtype & 2:
        issues.append("evidence_integrity_trigger_not_before")
    if not tgtype & 8 or not tgtype & 16:
        issues.append("evidence_integrity_trigger_missing_update_or_delete")
    if (
        trigger["function_schema"] != schema
        or trigger["function_name"] != EVIDENCE_INTEGRITY_FUNCTION
        or trigger["prokind"] != "f"
        or trigger["identity_arguments"] != ""
        or trigger["function_result"] != "trigger"
    ):
        issues.append("evidence_integrity_function_binding_changed")

    source = re.sub(r"\s+", " ", str(trigger["function_source"] or "")).upper()
    for marker, issue in (
        ("TG_OP", "evidence_integrity_function_missing_operation_branch"),
        ("DELETE", "evidence_integrity_function_missing_delete_protection"),
        ("IS DISTINCT FROM", "evidence_integrity_function_missing_null_safe_link_guard"),
        ("COMPLEMENT_REQUEST_ID", "evidence_integrity_function_missing_complement_link_guard"),
        ("REPLACES_EVIDENCE_ID", "evidence_integrity_function_missing_replacement_link_guard"),
        ("HISTORICALLY PROTECTED", "evidence_integrity_function_missing_delete_scope_guard"),
    ):
        if marker not in source:
            issues.append(issue)
    return tuple(issues)


def fingerprint_digest(payload: dict[str, object]) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _flyway_version(
    connection: psycopg.Connection[dict[str, Any]], schema: str
) -> tuple[bool, str | None, bool]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT to_regclass(%s) AS history", (f"{schema}.flyway_schema_history",))
        history_exists = cursor.fetchone()["history"] is not None
        if not history_exists:
            return False, None, False
        cursor.execute(
            sql.SQL(
                "SELECT version, success FROM {}.{} "
                "ORDER BY installed_rank DESC LIMIT 1"
            ).format(
                sql.Identifier(schema),
                sql.Identifier("flyway_schema_history"),
            )
        )
        row = cursor.fetchone()
        if row is None:
            return True, None, False
        return True, row["version"], bool(row["success"])


def _inspect_schema_on_connection(
    connection: psycopg.Connection[dict[str, Any]],
    schema: str,
) -> SchemaPreflight:
    tables = set(_table_names(connection, schema))
    history_exists, version, history_success = _flyway_version(connection, schema)

    if not tables and not history_exists:
        return SchemaPreflight(
            state="EMPTY",
            schema=schema,
            fingerprint_algorithm=FINGERPRINT_ALGORITHM,
            fingerprint=None,
            expected_v0_fingerprint=EXPECTED_V0_FINGERPRINT,
            application_table_count=0,
            current_version=None,
            action="MIGRATE_FROM_EMPTY",
        )

    if tables and not tables.issubset(MANAGED_TABLES):
        extras = tuple(sorted(tables - MANAGED_TABLES))
        return SchemaPreflight(
            state="UNKNOWN",
            schema=schema,
            fingerprint_algorithm=FINGERPRINT_ALGORITHM,
            fingerprint=None,
            expected_v0_fingerprint=EXPECTED_V0_FINGERPRINT,
            application_table_count=len(tables),
            current_version=version,
            action="REFUSE_WITHOUT_MUTATION",
            safe_details=(f"unexpected_application_tables={len(extras)}",),
        )

    if not history_exists and tables != V0_TABLES:
        return SchemaPreflight(
            state="PARTIAL",
            schema=schema,
            fingerprint_algorithm=FINGERPRINT_ALGORITHM,
            fingerprint=None,
            expected_v0_fingerprint=EXPECTED_V0_FINGERPRINT,
            application_table_count=len(tables),
            current_version=None,
            action="REFUSE_WITHOUT_MUTATION",
            safe_details=(f"expected_v0_tables={len(V0_TABLES)}",),
        )

    payload = fingerprint_payload(connection, schema)
    digest = fingerprint_digest(payload)

    if not history_exists:
        equivalent = digest == EXPECTED_V0_FINGERPRINT
        return SchemaPreflight(
            state="V0_EQUIVALENT" if equivalent else "DIVERGENT",
            schema=schema,
            fingerprint_algorithm=FINGERPRINT_ALGORITHM,
            fingerprint=digest,
            expected_v0_fingerprint=EXPECTED_V0_FINGERPRINT,
            application_table_count=len(tables),
            current_version=None,
            action=(
                "BASELINE_VERSION_1_WITHOUT_DDL"
                if equivalent
                else "REFUSE_WITHOUT_MUTATION"
            ),
        )

    integrity_issues = (
        _integrity_contract_issues(connection, schema)
        if version == EXPECTED_SCHEMA_VERSION
        else ()
    )
    managed = (
        history_success
        and version is not None
        and tables == MANAGED_TABLES
        and not integrity_issues
    )
    return SchemaPreflight(
        state="MANAGED" if managed else "DIVERGENT",
        schema=schema,
        fingerprint_algorithm=FINGERPRINT_ALGORITHM,
        fingerprint=digest,
        expected_v0_fingerprint=EXPECTED_V0_FINGERPRINT,
        application_table_count=len(tables),
        current_version=version,
        action="VALIDATE_AND_MIGRATE" if managed else "REFUSE_WITHOUT_MUTATION",
        safe_details=(
            ()
            if managed
            else (
                integrity_issues
                if integrity_issues
                else ("flyway_history_or_table_set_inconsistent",)
            )
        ),
    )


def inspect_schema(
    dsn: str,
    *,
    schema: str = "public",
    connection: psycopg.Connection[dict[str, Any]] | None = None,
) -> SchemaPreflight:
    """Inspect schema using a caller-owned connection when supplied.

    The traditional DSN interface retains its own read-only connection and
    lifecycle. A supplied connection is only queried; this function does not
    change its transaction mode or close, commit, or roll it back.
    """
    if connection is not None:
        return _inspect_schema_on_connection(connection, schema)
    with psycopg.connect(dsn, row_factory=dict_row) as owned_connection:
        owned_connection.execute("SET TRANSACTION READ ONLY")
        return _inspect_schema_on_connection(owned_connection, schema)


def assert_schema_current(
    dsn: str,
    *,
    schema: str = "public",
    expected_version: str = EXPECTED_SCHEMA_VERSION,
) -> None:
    """Read-only startup gate. It never creates, alters, repairs or seeds."""
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as connection:
            connection.execute("SET TRANSACTION READ ONLY")
            history_exists, version, success = _flyway_version(connection, schema)
            if not history_exists or not success or version != expected_version:
                raise SchemaStateError(
                    "Database schema is not at the required Flyway version. "
                        "Run the separate migration process before application startup."
                    )
            if expected_version == EXPECTED_SCHEMA_VERSION:
                issues = _integrity_contract_issues(connection, schema)
                if issues:
                    raise SchemaStateError(
                        "Database evidence-integrity objects do not match the V30 contract. "
                        "Schema validation refused startup."
                    )
            with connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL(
                        "SELECT phase, active FROM {}.{} WHERE capability_key = %s"
                    ).format(
                        sql.Identifier(schema),
                        sql.Identifier("sgi_schema_capabilities"),
                    ),
                    ("formal_schema_authority",),
                )
                row = cursor.fetchone()
                if row is None or row["phase"] != "ACTIVE" or not row["active"]:
                    raise SchemaStateError(
                        "Database schema cutover capability is not active. "
                        "Application startup was refused without mutation."
                    )
    except SchemaStateError:
        raise
    except psycopg.Error as exc:
        raise SchemaStateError(
            "Database schema version could not be verified safely. "
            "No schema mutation was attempted."
        ) from exc
