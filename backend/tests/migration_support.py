from __future__ import annotations

import hashlib
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import threading
from urllib.parse import unquote, urlparse

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


PROJECT_ROOT = Path(__file__).resolve().parents[2]
FLYWAY_CONFIG = PROJECT_ROOT / "backend" / "migrations" / "flyway.conf"
BASELINE_MIGRATION = (
    PROJECT_ROOT / "backend" / "migrations" / "sql" / "V1__baseline_v0.sql"
)
REFERENCE_SEED_MARKER = "-- Governed V0 reference seed. ACEX is preserved and inactive."
_migration_lock = threading.Lock()
_migrated_targets: set[str] = set()


class FlywayTestSupportError(RuntimeError):
    """Safe test diagnostic that never contains a DSN or password."""


@dataclass(frozen=True, slots=True)
class FlywayTestResult:
    exit_code: int
    stdout: str
    stderr: str


def _flyway_command() -> str:
    configured = os.getenv("SGI_FLYWAY_COMMAND", "").strip()
    if configured:
        path = Path(configured).expanduser().resolve()
        if path.is_file():
            return str(path)
        raise FlywayTestSupportError("Configured SGI_FLYWAY_COMMAND was not found.")
    discovered = shutil.which("flyway") or shutil.which("flyway.cmd")
    if discovered:
        return discovered
    raise FlywayTestSupportError(
        "Flyway CLI is required for PostgreSQL-backed tests. "
        "Set SGI_FLYWAY_COMMAND to the approved Flyway executable."
    )


def _jdbc_connection(dsn: str) -> tuple[str, str, str]:
    parsed = urlparse(dsn)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise FlywayTestSupportError("Test database URL must be PostgreSQL.")
    if not parsed.hostname or not parsed.path or parsed.path == "/":
        raise FlywayTestSupportError("Test database URL is incomplete.")
    port = parsed.port or 5432
    database = parsed.path.lstrip("/")
    jdbc = f"jdbc:postgresql://{parsed.hostname}:{port}/{database}"
    return jdbc, unquote(parsed.username or ""), unquote(parsed.password or "")


def run_flyway(
    dsn: str,
    *,
    schema: str = "public",
    arguments: tuple[str, ...] = ("migrate",),
    locations: Path | None = None,
) -> FlywayTestResult:
    jdbc, user, password = _jdbc_connection(dsn)
    environment = os.environ.copy()
    # Flyway's Windows launcher can mis-handle JAVA_HOME when it expands a
    # quoted executable path into JAVA_CMD.  Select the same Java installation
    # explicitly for this subprocess only; no process-wide or system setting
    # is changed.  An explicitly supplied FLYWAY_JAVA_CMD remains authoritative.
    if not environment.get("FLYWAY_JAVA_CMD", "").strip():
        java_home = environment.get("JAVA_HOME", "").strip()
        java_name = "java.exe" if os.name == "nt" else "java"
        java_candidate = Path(java_home) / "bin" / java_name if java_home else None
        if java_candidate is not None and java_candidate.is_file():
            environment["FLYWAY_JAVA_CMD"] = str(java_candidate)
    environment.update(
        {
            "FLYWAY_URL": jdbc,
            "FLYWAY_USER": user,
            "FLYWAY_PASSWORD": password,
            "FLYWAY_SCHEMAS": schema,
            "FLYWAY_DEFAULT_SCHEMA": schema,
        }
    )
    command = [
        _flyway_command(),
        f"-configFiles={FLYWAY_CONFIG.as_posix()}",
        "-outputType=json",
    ]
    if locations is not None:
        command.append(f"-locations=filesystem:{locations.resolve().as_posix()}")
    command.extend(arguments)
    completed = subprocess.run(
        command,
        cwd=PROJECT_ROOT,
        env=environment,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=180,
        check=False,
    )
    return FlywayTestResult(
        exit_code=completed.returncode,
        stdout=completed.stdout.replace(password, "<redacted>"),
        stderr=completed.stderr.replace(password, "<redacted>"),
    )


def apply_migrations(dsn: str, *, schema: str = "public") -> None:
    """Apply the repository migrations once per isolated test target."""
    target_key = hashlib.sha256(f"{dsn}\0{schema}".encode("utf-8")).hexdigest()
    with _migration_lock:
        if target_key in _migrated_targets:
            return
        completed = run_flyway(dsn, schema=schema)
        if completed.exit_code != 0:
            raise FlywayTestSupportError(
                "Flyway failed to prepare the isolated test database "
                f"(exit_code={completed.exit_code}). Connection details were redacted."
            )
        _migrated_targets.add(target_key)


def reset_reference_seed(dsn: str, *, schema: str = "public") -> None:
    """Reset test reference data from the single authoritative V1 seed section."""
    baseline = BASELINE_MIGRATION.read_text(encoding="utf-8")
    try:
        seed_sql = baseline.split(REFERENCE_SEED_MARKER, 1)[1]
    except IndexError as exc:
        raise FlywayTestSupportError(
            "The governed reference seed marker is missing from baseline V1."
        ) from exc
    with psycopg.connect(dsn) as connection:
        connection.execute(
            sql.SQL("SET search_path TO {}").format(sql.Identifier(schema))
        )
        connection.execute(seed_sql)
        ensure_synthetic_rule_versions(connection, course_id="curso-ciencia-computacao")
        connection.commit()


def ensure_synthetic_rule_versions(
    connection: psycopg.Connection,
    *,
    course_id: str,
    grade_id: str | None = None,
    replace_active: bool = False,
) -> None:
    """Provide isolated, explicitly synthetic publication data for legacy test fixtures."""
    from backend.app.services.academic_rule_versions import academic_rule_version_checksum

    publisher_id = "test-synthetic-rule-publisher"
    connection.execute(
        """
        INSERT INTO sgi_user_accounts (
            user_id, name, email, profile, password_hash, status, active,
            created_at, updated_at
        ) VALUES (
            %s, 'Publicador sintético de testes', 'synthetic.publisher@example.invalid',
            'ADMINISTRADOR', 'not-a-login-credential', 'ATIVA', TRUE, NOW(), NOW()
        ) ON CONFLICT (user_id) DO NOTHING
        """,
        (publisher_id,),
    )
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT course_id, code, name
            FROM sgi_courses
            WHERE course_id = %s
            """,
            (course_id,),
        )
        course = cursor.fetchone()
        if course is None:
            return
        if grade_id is None:
            cursor.execute(
                """
                SELECT grade_id, name
                FROM sgi_curriculum_grades
                WHERE course_id = %s AND active
                ORDER BY grade_id
                """,
                (course_id,),
            )
        else:
            cursor.execute(
                """
                SELECT grade_id, name
                FROM sgi_curriculum_grades
                WHERE course_id = %s AND grade_id = %s AND active
                ORDER BY grade_id
                """,
                (course_id, grade_id),
            )
        grades = cursor.fetchall()
        cursor.execute(
            """
            SELECT category_id, name, description, requires_manual_review
            FROM sgi_activity_categories
            WHERE course_id = %s AND nature = 'AC' AND active
            ORDER BY category_id
            """,
            (course_id,),
        )
        categories = cursor.fetchall()
        cursor.execute(
            """
            SELECT category_id, subcategory_id, name, description
            FROM sgi_activity_subcategories
            WHERE course_id = %s AND active
            ORDER BY category_id, subcategory_id
            """,
            (course_id,),
        )
        subcategories = cursor.fetchall()

        for grade in grades:
            cursor.execute(
                """
                SELECT nature, required_hours, mandatory
                FROM sgi_curricular_requirements
                WHERE grade_id = %s AND nature = 'AC' AND active
                ORDER BY requirement_id
                """,
                (grade["grade_id"],),
            )
            requirements = cursor.fetchall()
            cursor.execute(
                """
                SELECT rule_id, category_id, subtype, nature,
                       admission_year_start, admission_year_end, limit_type,
                       limit_hours, limit_unit, effective_from, effective_to,
                       requires_formal_proof, requires_manual_review, allows_unlisted
                FROM sgi_curricular_rules
                WHERE grade_id = %s AND nature = 'AC' AND active
                ORDER BY rule_id
                """,
                (grade["grade_id"],),
            )
            rules = cursor.fetchall()
            if not requirements or not rules:
                continue
            content: dict[str, object] = {
                "schema_version": 1,
                "course": {
                    "course_id": course["course_id"],
                    "code": course["code"],
                    "name": course["name"],
                },
                "grade": {"grade_id": grade["grade_id"], "name": grade["name"]},
                "validity": {
                    "effective_from": "2000-01-01T00:00:00+00:00",
                    "effective_to": None,
                },
                "requirements": [dict(item) for item in requirements],
                "categories": [
                    {
                        **dict(category),
                        "subcategories": [
                            {
                                "subcategory_id": child["subcategory_id"],
                                "name": child["name"],
                                "description": child["description"],
                            }
                            for child in subcategories
                            if child["category_id"] == category["category_id"]
                        ],
                    }
                    for category in categories
                ],
                "rules": [
                    {
                        "rule_id": rule["rule_id"],
                        "category_id": rule["category_id"],
                        "subcategory_id": rule["subtype"],
                        "nature": rule["nature"],
                        "admission_year_start": rule["admission_year_start"],
                        "admission_year_end": rule["admission_year_end"],
                        "limit_type": rule["limit_type"],
                        "limit_value": rule["limit_hours"],
                        "limit_unit": rule["limit_unit"],
                        "effective_from": rule["effective_from"].isoformat() if rule["effective_from"] else None,
                        "effective_to": rule["effective_to"].isoformat() if rule["effective_to"] else None,
                        "requires_formal_proof": rule["requires_formal_proof"],
                        "requires_manual_review": rule["requires_manual_review"],
                        "allows_unlisted": rule["allows_unlisted"],
                    }
                    for rule in rules
                ],
            }
            checksum = academic_rule_version_checksum(content)
            version_number = 1
            rule_version_id = f"test-synthetic-{grade['grade_id']}"
            if replace_active:
                cursor.execute(
                    """
                    SELECT checksum
                    FROM sgi_academic_rule_versions
                    WHERE course_id = %s AND grade_id = %s AND status = 'ACTIVE'
                    FOR UPDATE
                    """,
                    (course_id, grade["grade_id"]),
                )
                active = cursor.fetchone()
                if active is not None and active["checksum"] == checksum:
                    continue
                if active is not None:
                    cursor.execute(
                        """
                        UPDATE sgi_academic_rule_versions
                        SET status = 'SUPERSEDED',
                            state_version = state_version + 1,
                            superseded_at = NOW()
                        WHERE course_id = %s AND grade_id = %s AND status = 'ACTIVE'
                        """,
                        (course_id, grade["grade_id"]),
                    )
                cursor.execute(
                    """
                    SELECT COALESCE(MAX(version_number), 0) + 1 AS next_version
                    FROM sgi_academic_rule_versions
                    WHERE course_id = %s AND grade_id = %s
                    """,
                    (course_id, grade["grade_id"]),
                )
                version_number = int(cursor.fetchone()["next_version"])
                rule_version_id = (
                    f"test-synthetic-{grade['grade_id']}-{checksum[:12]}"
                )
            cursor.execute(
                """
                INSERT INTO sgi_academic_rule_versions (
                    rule_version_id, course_id, grade_id, version_number,
                    checksum, canonical_content, effective_from, effective_to,
                    status, state_version, approved_by, approved_at,
                    activated_by, activated_at, created_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s,
                    '2000-01-01T00:00:00Z', NULL, 'ACTIVE', 2,
                    %s, NOW(), %s, NOW(), NOW()
                ) ON CONFLICT DO NOTHING
                """,
                (
                    rule_version_id,
                    course["course_id"],
                    grade["grade_id"],
                    version_number,
                    checksum,
                    Jsonb(content),
                    publisher_id,
                    publisher_id,
                ),
            )
