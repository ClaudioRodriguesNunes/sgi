from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.domain.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    Capability,
    decide_authorization,
)


class ReportAuthorizationError(PermissionError):
    pass


class ReportResourceNotFoundError(LookupError):
    pass


class InvalidReportQueryError(ValueError):
    def __init__(self, message: str, *, code: str = "INVALID_QUERY", field_errors: list[dict[str, str]] | None = None):
        super().__init__(message)
        self.code = code
        self.field_errors = field_errors or []


@dataclass(frozen=True, slots=True)
class ReportPage:
    items: list[dict[str, Any]]
    page_size: int
    has_more: bool
    next_cursor: str | None
    reference_at: datetime
    filters: dict[str, Any]
    order: list[str]
    report_type: str
    metric_name: str
    metric_unit: str
    metric_value: int


_CURSOR_KEY = b"sgi-ov2-04-report-cursor-v1"

ADVANCED_REPORT_TYPES = frozenset(
    {"DIST_REFERENCE_SEMESTER", "PROJECT_HOURS", "SCHOLARSHIP_HOURS"}
)
ANALYTICAL_MEASURES = frozenset(
    {"declared_hours", "calculated_hours", "approved_hours", "contributions_count"}
)
SCHOLARSHIP_CONDITIONS = ("COM_BOLSA", "SEM_BOLSA", "DESCONHECIDO")


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    raise TypeError(f"Unsupported cursor value: {type(value).__name__}")


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def encode_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, default=_json_default, separators=(",", ":"), sort_keys=True).encode()
    signature = hmac.new(_CURSOR_KEY, raw, hashlib.sha256).digest()
    encoded_raw = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    encoded_signature = base64.urlsafe_b64encode(signature).decode().rstrip("=")
    return f"{encoded_raw}.{encoded_signature}"


def decode_cursor(value: str) -> dict[str, Any]:
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise InvalidReportQueryError("Cursor inválido.", code="INVALID_CURSOR")
    try:
        if "." in value:
            if value.count(".") != 1:
                raise ValueError
            encoded_raw, encoded_signature = value.split(".")
            raw = base64.b64decode(
                encoded_raw + "=" * (-len(encoded_raw) % 4),
                altchars=b"-_",
                validate=True,
            )
            signature = base64.b64decode(
                encoded_signature + "=" * (-len(encoded_signature) % 4),
                altchars=b"-_",
                validate=True,
            )
        else:
            padded = value + "=" * (-len(value) % 4)
            encoded = base64.b64decode(padded, altchars=b"-_", validate=True)
            if len(encoded) < 34 or encoded[-33] != ord("."):
                raise ValueError
            raw, signature = encoded[:-33], encoded[-32:]
        if not hmac.compare_digest(hmac.new(_CURSOR_KEY, raw, hashlib.sha256).digest(), signature):
            raise ValueError
        payload = json.loads(raw)
    except (ValueError, TypeError, json.JSONDecodeError, binascii.Error, UnicodeDecodeError):
        raise InvalidReportQueryError("Cursor inválido.", code="INVALID_CURSOR") from None
    if not isinstance(payload, dict):
        raise InvalidReportQueryError("Cursor inválido.", code="INVALID_CURSOR")
    return payload


def normalize_page_size(value: int | None) -> int:
    if value is None:
        return 25
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 100:
        raise InvalidReportQueryError("page_size deve estar entre 1 e 100.", field_errors=[{"field": "page_size", "code": "RANGE"}])
    return value


def normalize_text(value: str | None, field: str = "q") -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not 1 <= len(value) <= 80:
        raise InvalidReportQueryError(f"{field} deve ter entre 1 e 80 caracteres.", field_errors=[{"field": field, "code": "RANGE"}])
    return value


def normalize_id(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not 1 <= len(value) <= 80:
        raise InvalidReportQueryError(f"{field} inválido.", field_errors=[{"field": field, "code": "INVALID"}])
    return value


def normalize_semester(value: str | None) -> str | None:
    value = normalize_id(value, "reference_semester")
    if value is not None and (len(value) != 6 or value[4] != "." or value[:4].isdigit() is False or value[5] not in "12"):
        raise InvalidReportQueryError("reference_semester inválido.", field_errors=[{"field": "reference_semester", "code": "FORMAT"}])
    return value


_DOCENTE_STATUSES = {"SUBMETIDO", "EM_ANALISE", "DEVOLVIDO_PARA_CORRECAO", "VALIDADO", "VALIDADO_PARCIAL", "RECUSADO", "DUPLICADO", "REDUNDANTE", "ARQUIVADO"}
_INSTITUTIONAL_STATUSES = {"SEM_ENCAMINHAMENTO_INSTITUCIONAL", "ENCAMINHADO_PARA_TRAMITACAO", "AGUARDANDO_CONFIRMACAO_IDUFF", "CONFIRMADO_ACADEMICAMENTE"}


def normalize_status(value: str | None, field: str) -> str | None:
    normalized = normalize_id(value, field)
    if normalized is not None and normalized not in (_DOCENTE_STATUSES if field == "docente_status" else _INSTITUTIONAL_STATUSES):
        raise InvalidReportQueryError(f"{field} inválido.", field_errors=[{"field": field, "code": "ENUM"}])
    return normalized


def _strict_report_cursor(
    cursor: str | None,
    *,
    account: UserAccount,
    report_type: str,
    filters: dict[str, Any],
    course_ids: tuple[str, ...],
    key_fields: tuple[tuple[str, type | tuple[type, ...]], ...],
    reference_at_override: datetime | None = None,
) -> tuple[datetime, dict[str, Any] | None]:
    if cursor is None:
        return (reference_at_override or datetime.now(UTC)).astimezone(UTC), None
    payload = decode_cursor(cursor)
    expected_payload_fields = {
        "actor", "report_type", "filters", "course_ids", "reference_at", "key_schema", "last_key"
    }
    if set(payload) != expected_payload_fields:
        raise InvalidReportQueryError("Cursor inválido.", code="INVALID_CURSOR")
    if (
        payload["actor"] != account.user_id
        or payload["report_type"] != report_type
        or payload["key_schema"] != f"{report_type}:v1"
        or payload["filters"] != filters
        or payload["course_ids"] != list(course_ids)
    ):
        raise InvalidReportQueryError("Cursor incompatível com a consulta.", code="INVALID_CURSOR")
    last_key = payload["last_key"]
    if not isinstance(last_key, dict) or set(last_key) != {field for field, _ in key_fields}:
        raise InvalidReportQueryError("Cursor inválido.", code="INVALID_CURSOR")
    for field, expected_type in key_fields:
        value = last_key[field]
        if isinstance(value, bool) or not isinstance(value, expected_type):
            raise InvalidReportQueryError("Cursor inválido.", code="INVALID_CURSOR")
    try:
        reference_at = datetime.fromisoformat(str(payload["reference_at"]).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise InvalidReportQueryError("Cursor inválido.", code="INVALID_CURSOR") from None
    if reference_at.tzinfo is None or reference_at.utcoffset() is None:
        raise InvalidReportQueryError("Cursor inválido.", code="INVALID_CURSOR")
    return reference_at.astimezone(UTC), last_key


class AcademicReportsRepository:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def capabilities(self, user_id: str) -> frozenset[Capability]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT capability FROM sgi_user_capability_grants WHERE user_id=%(user_id)s AND active=TRUE", {"user_id": user_id})
                return frozenset(Capability(str(row["capability"])) for row in cursor.fetchall())

    def validator_course_ids(self, user_id: str) -> tuple[str, ...]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT assignment.course_id
                       FROM sgi_validator_courses assignment
                       INNER JOIN sgi_courses course ON course.course_id=assignment.course_id AND course.active=TRUE
                       WHERE assignment.user_id=%(user_id)s
                         AND assignment.active=TRUE
                         AND assignment.valid_from <= NOW()
                         AND (assignment.valid_to IS NULL OR assignment.valid_to > NOW())
                       ORDER BY assignment.course_id""",
                    {"user_id": user_id},
                )
                return tuple(str(row["course_id"]) for row in cursor.fetchall())

    def active_course_ids(self) -> tuple[str, ...]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT course_id FROM sgi_courses WHERE active=TRUE ORDER BY course_id")
                return tuple(str(row["course_id"]) for row in cursor.fetchall())

    def authorize(self, account: UserAccount, capability: Capability, *, course_id: str | None = None, ownership_user_id: str | None = None) -> tuple[str, ...]:
        grants = self.capabilities(account.user_id)
        ownership_required = account.profile is UserProfile.ALUNO
        resource_owner_user_id = (
            ownership_user_id or account.user_id
            if ownership_required
            else ownership_user_id
        )
        decision = decide_authorization(
            AuthorizationRequest(
                actor=account,
                required_capability=capability,
                granted_capabilities=grants,
                ownership_required=ownership_required,
                resource_owner_user_id=resource_owner_user_id,
            )
        )
        if decision is not AuthorizationDecision.ALLOW:
            raise ReportAuthorizationError(f"Conta sem a capacidade persistida {capability.value}.")
        if account.profile is UserProfile.ALUNO:
            if ownership_user_id is not None and ownership_user_id != account.user_id:
                raise ReportResourceNotFoundError("Recurso não encontrado.")
            return (course_id,) if course_id else self._student_course_ids(account.user_id)
        if account.profile is UserProfile.VALIDADOR:
            course_ids = self.validator_course_ids(account.user_id)
            if course_id is not None and course_id not in course_ids:
                raise ReportAuthorizationError("Curso fora do escopo autorizado.")
            return (course_id,) if course_id else course_ids
        if account.profile is UserProfile.ADMINISTRADOR:
            course_ids = self.active_course_ids()
            if course_id is not None and course_id not in course_ids:
                raise ReportResourceNotFoundError("Recurso não encontrado.")
            return (course_id,) if course_id else course_ids
        raise ReportAuthorizationError("Conta sem perfil de relatório.")

    def authorize_history(self, account: UserAccount) -> tuple[str, ...]:
        return self.authorize(account, Capability.VIEW_DASHBOARDS, ownership_user_id=account.user_id)

    def authorize_operational_aggregate(
        self, account: UserAccount, *, course_id: str
    ) -> tuple[str, ...]:
        if account.profile not in {UserProfile.VALIDADOR, UserProfile.ADMINISTRADOR}:
            raise ReportAuthorizationError("Relatório agregado indisponível para este perfil.")
        return self.authorize(
            account, Capability.VIEW_OPERATIONAL_REPORTS, course_id=course_id
        )

    def operational_report_courses(self, account: UserAccount) -> list[dict[str, Any]]:
        if account.profile not in {UserProfile.VALIDADOR, UserProfile.ADMINISTRADOR}:
            raise ReportAuthorizationError("Fonte de cursos operacionais indisponível para este perfil.")
        course_ids = self.authorize(account, Capability.VIEW_OPERATIONAL_REPORTS)
        if not course_ids:
            return []
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT course_id, code, name, active
                       FROM sgi_courses
                       WHERE active=TRUE AND course_id = ANY(%(course_ids)s)
                       ORDER BY code, course_id""",
                    {"course_ids": list(course_ids)},
                )
                return [dict(row) for row in cursor.fetchall()]

    def operational_report_course_grades(self, account: UserAccount) -> list[dict[str, Any]]:
        if account.profile not in {UserProfile.VALIDADOR, UserProfile.ADMINISTRADOR}:
            raise ReportAuthorizationError("Fonte de cursos operacionais indisponível para este perfil.")
        course_ids = self.authorize(account, Capability.VIEW_OPERATIONAL_REPORTS)
        if not course_ids:
            return []
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT course.course_id, course.code, course.name,
                              grade.grade_id, grade.name AS grade_name
                       FROM sgi_courses course
                       INNER JOIN sgi_curriculum_grades grade
                         ON grade.course_id = course.course_id AND grade.active = TRUE
                       WHERE course.active = TRUE AND course.course_id = ANY(%(course_ids)s)
                       ORDER BY course.course_id ASC, grade.grade_id ASC""",
                    {"course_ids": list(course_ids)},
                )
                grouped: dict[str, dict[str, Any]] = {}
                for row in cursor.fetchall():
                    course_id = str(row["course_id"])
                    grouped.setdefault(
                        course_id,
                        {"course_id": course_id, "code": str(row["code"]), "name": str(row["name"]), "grades": []},
                    )["grades"].append({"grade_id": str(row["grade_id"]), "name": str(row["grade_name"])})
                return [grouped[key] for key in sorted(grouped)]

    def compare_courses(
        self,
        account: UserAccount,
        *,
        selections: list[dict[str, str]],
        filters: dict[str, str | None],
    ) -> dict[str, Any]:
        """Build deterministic side-by-side course/grade facts after authorization."""
        if not 2 <= len(selections) <= 8:
            raise InvalidReportQueryError(
                "A comparação exige entre 2 e 8 seleções de curso e grade.",
                field_errors=[{"field": "selections", "code": "CARDINALITY"}],
            )
        normalized_selections: list[tuple[str, str]] = []
        for index, selection in enumerate(selections):
            course_id = normalize_id(selection.get("course_id"), f"selections[{index}].course_id")
            grade_id = normalize_id(selection.get("grade_id"), f"selections[{index}].grade_id")
            if course_id is None or grade_id is None:
                raise InvalidReportQueryError(
                    "Cada seleção precisa informar curso e grade.",
                    field_errors=[{"field": f"selections[{index}]", "code": "REQUIRED"}],
                )
            pair = (course_id, grade_id)
            if pair in normalized_selections:
                raise InvalidReportQueryError(
                    "As seleções de curso e grade devem ser distintas.",
                    field_errors=[{"field": f"selections[{index}]", "code": "DUPLICATE"}],
                )
            normalized_selections.append(pair)

        reference_semester = normalize_semester(filters.get("reference_semester"))
        rule_version_id = normalize_id(filters.get("rule_version_id"), "rule_version_id")
        category_id = normalize_id(filters.get("category_id"), "category_id")
        subcategory_id = normalize_id(filters.get("subcategory_id"), "subcategory_id")

        # This is deliberately the first resource check. No course or grade
        # existence query is made until every selected course is authorized.
        authorized_course_ids = self.authorize(account, Capability.VIEW_OPERATIONAL_REPORTS)
        authorized_set = set(authorized_course_ids)
        if any(course_id not in authorized_set for course_id, _ in normalized_selections):
            raise ReportAuthorizationError("Ao menos um curso está fora do escopo autorizado.")

        reference_at = datetime.now(UTC)
        sorted_selections = sorted(normalized_selections, key=lambda pair: (pair[0], pair[1]))
        pair_clauses = [
            f"(course.course_id = %(course_{index})s AND grade.grade_id = %(grade_{index})s)"
            for index, _ in enumerate(sorted_selections)
        ]
        pair_params = {
            key: value
            for index, (course_id, grade_id) in enumerate(sorted_selections)
            for key, value in ((f"course_{index}", course_id), (f"grade_{index}", grade_id))
        }
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    f"""SELECT course.course_id, course.code, course.name,
                              grade.grade_id, grade.name AS grade_name
                         FROM sgi_courses course
                         INNER JOIN sgi_curriculum_grades grade
                           ON grade.course_id = course.course_id
                          AND grade.active = TRUE
                         WHERE course.active = TRUE
                           AND ({' OR '.join(pair_clauses)})""",
                    pair_params,
                )
                resource_rows = list(cursor.fetchall())
        resource_by_pair = {
            (str(row["course_id"]), str(row["grade_id"])): row
            for row in resource_rows
        }
        missing = [pair for pair in sorted_selections if pair not in resource_by_pair]
        if missing:
            raise ReportResourceNotFoundError("Curso ou grade não encontrado.")

        sides = [
            self._comparison_side(
                account,
                resource_by_pair[pair],
                reference_at=reference_at,
                reference_semester=reference_semester,
                rule_version_id=rule_version_id,
                category_id=category_id,
                subcategory_id=subcategory_id,
            )
            for pair in sorted_selections
        ]
        return {
            "sides": sides,
            "filters": {
                "reference_semester": reference_semester,
                "rule_version_id": rule_version_id,
                "category_id": category_id,
                "subcategory_id": subcategory_id,
            },
            "query_definition": {
                "report_type": "COURSE_GRADE_COMPARISON",
                "filters": {
                    "reference_semester": reference_semester,
                    "rule_version_id": rule_version_id,
                    "category_id": category_id,
                    "subcategory_id": subcategory_id,
                },
                "order": ["course_id:asc", "grade_id:asc", "rule_version_id:asc:nulls_last"],
                "reference_at": reference_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            },
            "correlation_id": get_correlation_id(),
        }

    def _comparison_side(
        self,
        account: UserAccount,
        resource: dict[str, Any],
        *,
        reference_at: datetime,
        reference_semester: str | None,
        rule_version_id: str | None,
        category_id: str | None,
        subcategory_id: str | None,
    ) -> dict[str, Any]:
        course_id = str(resource["course_id"])
        grade_id = str(resource["grade_id"])
        params: dict[str, Any] = {
            "course_id": course_id,
            "grade_id": grade_id,
            "reference_at": reference_at,
            "reference_semester": reference_semester,
            "rule_version_id": rule_version_id,
            "category_id": category_id,
            "subcategory_id": subcategory_id,
        }
        query = """
            WITH contributions AS (
                SELECT submitted.academic_rule_version_id AS rule_version_id,
                       submitted.academic_rule_checksum AS checksum,
                       version.version_number,
                       CASE
                         WHEN jsonb_typeof(submitted.academic_calculation_snapshot) = 'object'
                          AND submitted.academic_calculation_snapshot->'course'->>'course_id' = submitted.course_id
                          AND submitted.academic_calculation_snapshot->'grade'->>'grade_id' = submitted.grade_id
                          AND submitted.academic_rule_version_id IS NOT NULL
                          AND submitted.academic_rule_checksum IS NOT NULL
                          AND version.rule_version_id IS NOT NULL
                          AND version.checksum = submitted.academic_rule_checksum
                          AND jsonb_typeof(submitted.academic_calculation_snapshot->'calculation_parameters'->'rule_version_number') = 'number'
                          AND (submitted.academic_calculation_snapshot->'calculation_parameters'->>'rule_version_number') ~ '^[0-9]+$'
                          AND (submitted.academic_calculation_snapshot->'calculation_parameters'->>'rule_version_number')::numeric = version.version_number
                         THEN TRUE ELSE FALSE END AS snapshot_valid,
                       CASE
                         WHEN jsonb_typeof(submitted.academic_calculation_snapshot->'calculated_hours') = 'number'
                          AND (submitted.academic_calculation_snapshot->>'calculated_hours') ~ '^[0-9]+$'
                         THEN (submitted.academic_calculation_snapshot->>'calculated_hours')::integer
                         ELSE NULL END AS calculated_hours
                FROM sgi_submitted_certificates submitted
                INNER JOIN sgi_certificate_revisions revision
                  ON revision.revision_id = submitted.current_revision_id
                LEFT JOIN sgi_academic_rule_versions version
                  ON version.rule_version_id = submitted.academic_rule_version_id
                WHERE submitted.course_id = %(course_id)s
                  AND submitted.grade_id = %(grade_id)s
                  AND revision.category_nature = 'AC'
                  AND submitted.submitted_at <= %(reference_at)s
                  AND (%(reference_semester)s::text IS NULL OR revision.reference_semester = %(reference_semester)s::text)
                  AND (%(rule_version_id)s::text IS NULL OR submitted.academic_rule_version_id = %(rule_version_id)s::text)
                  AND (%(category_id)s::text IS NULL OR COALESCE(submitted.final_category_id, revision.category_id) = %(category_id)s::text)
                  AND (%(subcategory_id)s::text IS NULL OR COALESCE(submitted.final_subtype, revision.subtype) = %(subcategory_id)s::text)
            )
            SELECT COUNT(*)::integer AS contributions_count,
                   COALESCE(JSONB_AGG(DISTINCT jsonb_build_object(
                       'version_id', rule_version_id,
                       'version_number', version_number,
                       'checksum', checksum
                   )) FILTER (WHERE rule_version_id IS NOT NULL AND checksum IS NOT NULL), '[]'::jsonb) AS versions,
                   BOOL_OR(NOT snapshot_valid OR calculated_hours IS NULL) AS has_inconclusive_snapshot
            FROM contributions
        """
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, params)
                aggregate = cursor.fetchone()
                cursor.execute(
                    """SELECT required_hours
                       FROM sgi_curricular_requirements
                       WHERE grade_id = %(grade_id)s AND nature = 'AC' AND active = TRUE""",
                    {"grade_id": grade_id},
                )
                required_rows = list(cursor.fetchall())
                cursor.execute(
                    """SELECT rule_version_id, version_number, checksum
                       FROM sgi_academic_rule_versions
                       WHERE course_id = %(course_id)s AND grade_id = %(grade_id)s
                         AND status = 'ACTIVE'
                         AND effective_from <= %(reference_at)s
                         AND (effective_to IS NULL OR effective_to > %(reference_at)s)
                         AND (%(rule_version_id)s::text IS NULL OR rule_version_id = %(rule_version_id)s::text)
                       ORDER BY rule_version_id ASC""",
                    {
                        "course_id": course_id,
                        "grade_id": grade_id,
                        "reference_at": reference_at,
                        "rule_version_id": rule_version_id,
                    },
                )
                active_versions = list(cursor.fetchall())

        versions_by_id = {
            str(row["version_id"]): {
                "version_id": str(row["version_id"]),
                "version_number": int(row["version_number"]),
                "checksum": str(row["checksum"]),
            }
            for row in (aggregate["versions"] or [])
            if row.get("version_id") and row.get("checksum")
        }
        for row in active_versions:
            versions_by_id[str(row["rule_version_id"])] = {
                "version_id": str(row["rule_version_id"]),
                "version_number": int(row["version_number"]),
                "checksum": str(row["checksum"]),
            }
        versions = sorted(versions_by_id.values(), key=lambda item: (item["version_id"], item["checksum"]))
        contribution_count = int(aggregate["contributions_count"] or 0)
        limitations: list[dict[str, str]] = []
        if bool(aggregate["has_inconclusive_snapshot"]):
            limitations.append({"code": "SNAPSHOT_INCOMPLETE_OR_INCONSISTENT", "message": "Há contribuição sem snapshot acadêmico íntegro, versão ou checksum verificável."})
        if contribution_count:
            limitations.append({"code": "COURSE_GRADE_GRANULARITY_UNSUPPORTED", "message": "A fonte disponível está em contribuições/breakdowns; não há agregado autoritativo de curso e grade para publicar um total novo."})
        if len(required_rows) != 1:
            limitations.append({"code": "REQUIRED_HOURS_NOT_AUTHORITATIVE", "message": "A carga mínima AC não possui uma configuração única e ativa para a grade."})

        def metric(
            key: str,
            value: int | None,
            *,
            state: str,
            availability: str,
            formula: str,
            metric_limitations: list[dict[str, str]] | None = None,
        ) -> dict[str, Any]:
            return {
                "key": key,
                "unit": "HOURS",
                "value": value,
                "state": state,
                "calculation_status": state,
                "availability": availability,
                "formula": formula,
                "population": "AC_SUBMITTED_CURRENT_REVISION",
                "limitations": sorted(metric_limitations or [], key=lambda item: (item["code"], item["message"])),
            }

        metrics = [
            metric(
                "DECLARED_HOURS",
                None,
                state="INCONCLUSIVE" if contribution_count else "COMPLETE", availability="INCONCLUSIVE" if contribution_count else "ABSENT",
                formula="A fonte disponível preserva declared_hours por contribuição; total curso/grade não é autorizado sem agregado existente.",
                metric_limitations=limitations if contribution_count else [],
            ),
            metric(
                "CALCULATED_HOURS",
                None,
                state="INCONCLUSIVE" if contribution_count else "COMPLETE", availability="INCONCLUSIVE" if contribution_count else "ABSENT",
                formula="Snapshots calculados são preservados por contribuição; total curso/grade não é recalculado nem somado sem agregado existente.",
                metric_limitations=limitations if contribution_count else [],
            ),
            metric(
                "APPROVED_HOURS",
                None,
                state="INCONCLUSIVE" if contribution_count else "COMPLETE", availability="INCONCLUSIVE" if contribution_count else "ABSENT",
                formula="homologated_hours é preservada por contribuição elegível; total curso/grade não é criado sem agregado existente.",
                metric_limitations=limitations if contribution_count else [],
            ),
            metric(
                "REQUIRED_HOURS",
                int(required_rows[0]["required_hours"]) if len(required_rows) == 1 else None,
                state="COMPLETE" if len(required_rows) == 1 else "INCONCLUSIVE",
                availability="PRESENT" if len(required_rows) == 1 else "INCONCLUSIVE",
                formula="required_hours da configuração AC ativa única da grade.",
                metric_limitations=limitations if len(required_rows) != 1 else [],
            ),
            metric(
                "MISSING_HOURS",
                None,
                state="COMPLETE" if not contribution_count else "INCONCLUSIVE",
                availability="ABSENT" if not contribution_count else "INCONCLUSIVE",
                formula="Não calculado neste agregado: exige fórmula e população por estudante explicitamente suportadas.",
                metric_limitations=[] if not contribution_count else [{"code": "STUDENT_GRANULARITY_REQUIRED", "message": "A insuficiência não é somada entre estudantes sem fórmula autorizada por estudante."}],
            ),
        ]

        breakdown_filters = {
            "course_id": course_id,
            "grade_id": grade_id,
            "rule_version_id": rule_version_id,
            "category_id": category_id,
            "subcategory_id": subcategory_id,
            "_reference_semester": reference_semester,
            "_student_id": None,
        }
        breakdown_page = self.hours_by_category(
            account,
            filters=breakdown_filters,
            course_ids=(course_id,),
            page_size=100,
            cursor=None,
            reference_at=reference_at,
        )
        breakdown_limitations: list[dict[str, str]] = []
        if breakdown_page.has_more:
            breakdown_limitations.append({"code": "BREAKDOWN_PAGE_LIMIT", "message": "A decomposição excede o limite seguro de linhas retornadas."})
        return {
            "course": {"course_id": course_id, "code": str(resource["code"]), "name": str(resource["name"])},
            "grade": {"grade_id": grade_id, "name": str(resource["grade_name"])},
            "rule_context": {
                "versions": versions,
                "version_ids": [item["version_id"] for item in versions],
                "checksums": [item["checksum"] for item in versions],
                "reference_at": reference_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            },
            "metrics": metrics,
            "breakdowns": breakdown_page.items,
            "limitations": sorted(limitations + breakdown_limitations, key=lambda item: (item["code"], item["message"])),
            "query_definition": {
                "report_type": "COURSE_GRADE_COMPARISON_SIDE",
                "filters": {
                    "course_id": course_id,
                    "grade_id": grade_id,
                    "reference_semester": reference_semester,
                    "rule_version_id": rule_version_id,
                    "category_id": category_id,
                    "subcategory_id": subcategory_id,
                },
                "order": ["course_id:asc", "grade_id:asc", "rule_version_id:asc:nulls_last", "category_id:asc:nulls_last", "subcategory_id:asc:nulls_last"],
                "reference_at": reference_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            },
            "generated_at": reference_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
            "correlation_id": get_correlation_id(),
        }

    def duplicate_assessments(self, certificate_id: str) -> list[dict[str, Any]]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """SELECT assessment.*, snapshot.correlation_id, author.name AS author_name
                       FROM sgi_certificate_duplicate_assessments assessment
                       INNER JOIN sgi_certificate_duplicate_evidence_snapshots snapshot ON snapshot.snapshot_id=assessment.snapshot_id
                       INNER JOIN sgi_user_accounts author ON author.user_id=assessment.author_user_id
                       WHERE assessment.certificate_id=%(certificate_id)s
                       ORDER BY assessment.decided_at DESC, assessment.assessment_id DESC""",
                    {"certificate_id": certificate_id},
                )
                return list(cursor.fetchall())

    def _student_course_ids(self, user_id: str) -> tuple[str, ...]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT course_id FROM sgi_academic_profiles WHERE user_id=%(user_id)s ORDER BY course_id", {"user_id": user_id})
                return tuple(str(row["course_id"]) for row in cursor.fetchall())

    @staticmethod
    def _base_from() -> str:
        return """FROM sgi_submitted_certificates submitted
        INNER JOIN sgi_certificate_revisions revision ON revision.revision_id=submitted.current_revision_id
        INNER JOIN sgi_user_accounts account ON account.user_id=submitted.user_id
        INNER JOIN sgi_academic_profiles profile ON profile.profile_id=submitted.profile_id
        INNER JOIN sgi_courses course ON course.course_id=submitted.course_id AND course.active=TRUE
        INNER JOIN sgi_curriculum_grades grade ON grade.grade_id=submitted.grade_id AND grade.course_id=submitted.course_id AND grade.active=TRUE"""

    @staticmethod
    def _select() -> str:
        return """SELECT submitted.certificate_id, submitted.user_id, submitted.course_id, submitted.grade_id,
            submitted.docente_status, submitted.institutional_status, submitted.homologated_hours,
            submitted.decision_justification, submitted.decision_author_user_id, decision_author.name AS decision_author_name,
            submitted.decided_at, submitted.submitted_at, submitted.current_revision_id AS revision_id,
            submitted.current_revision_number AS revision_number, submitted.academic_rule_version_id,
            submitted.academic_rule_checksum, submitted.academic_calculation_snapshot,
            revision.category_id, revision.category_nature, revision.subtype, revision.activity_title,
            revision.declared_hours, revision.reference_semester, revision.original_filename,
            account.name AS student_name, profile.enrollment AS student_enrollment,
            course.name AS course_name, course.code AS course_code, grade.name AS grade_name"""

    def _rows(self, *, account: UserAccount, report_type: str, filters: dict[str, Any], course_ids: tuple[str, ...], page_size: int, cursor: str | None, order: list[str], student_id: str | None = None, rejected: bool = False, reference_at: datetime | None = None) -> ReportPage:
        reference_at = (reference_at or datetime.now(UTC)).astimezone(UTC)
        cursor_payload: dict[str, Any] | None = None
        if cursor:
            cursor_payload = decode_cursor(cursor)
            if cursor_payload.get("actor") != account.user_id or cursor_payload.get("report_type") != report_type or cursor_payload.get("filters") != filters or cursor_payload.get("course_ids") != list(course_ids):
                raise InvalidReportQueryError("Cursor incompatível com a consulta.", code="INVALID_CURSOR")
            try:
                reference_at = datetime.fromisoformat(str(cursor_payload["reference_at"]).replace("Z", "+00:00"))
            except ValueError:
                raise InvalidReportQueryError("Cursor inválido.", code="INVALID_CURSOR") from None

        conditions = ["submitted.course_id = ANY(%(course_ids)s)", "revision.category_nature = 'AC'"]
        params: dict[str, Any] = {"course_ids": list(course_ids), "reference_at": reference_at, "limit": page_size + 1}
        if student_id:
            conditions.append("submitted.user_id = %(student_id)s")
            params["student_id"] = student_id
        if rejected:
            conditions.append("submitted.docente_status = 'RECUSADO'")
            conditions.append("submitted.decided_at <= %(reference_at)s")
        else:
            conditions.append("submitted.submitted_at <= %(reference_at)s")
        if report_type == "PENDING_VALIDATION":
            conditions.append("submitted.docente_status = 'SUBMETIDO'")
        elif report_type == "AWAITING_IDUFF":
            conditions.append("submitted.institutional_status = 'AGUARDANDO_CONFIRMACAO_IDUFF'")
        if filters.get("q"):
            conditions.append("(account.name ILIKE %(q)s ESCAPE '!' OR profile.enrollment ILIKE %(q)s ESCAPE '!' OR revision.activity_title ILIKE %(q)s ESCAPE '!')")
            params["q"] = "%" + str(filters["q"]).replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        for key, column in (("reference_semester", "revision.reference_semester"), ("category_id", "revision.category_id"), ("grade_id", "submitted.grade_id"), ("course_id", "submitted.course_id"), ("docente_status", "submitted.docente_status"), ("institutional_status", "submitted.institutional_status")):
            if filters.get(key) is not None:
                conditions.append(f"{column} = %({key})s")
                params[key] = filters[key]
        if filters.get("_rule_version_id") is not None:
            conditions.append(
                "submitted.academic_rule_version_id = %(_rule_version_id)s"
            )
            params["_rule_version_id"] = filters["_rule_version_id"]
        if filters.get("decided_from"):
            conditions.append("submitted.decided_at >= %(decided_from)s::date")
            params["decided_from"] = filters["decided_from"]
        if filters.get("decided_to"):
            conditions.append("submitted.decided_at < (%(decided_to)s::date + INTERVAL '1 day')")
            params["decided_to"] = filters["decided_to"]
        if cursor_payload:
            last = cursor_payload.get("last")
            if not isinstance(last, list) or len(last) != 2:
                raise InvalidReportQueryError("Cursor inválido.", code="INVALID_CURSOR")
            params["last_time"], params["last_id"] = last
            descending = order[0].endswith(":desc")
            operator = "<" if descending else ">"
            time_col = "submitted.decided_at" if rejected else "submitted.submitted_at"
            conditions.append(f"({time_col}, submitted.certificate_id) {operator} (%(last_time)s, %(last_id)s)")

        descending = order[0].endswith(":desc")
        direction = "DESC" if descending else "ASC"
        time_col = "submitted.decided_at" if rejected else "submitted.submitted_at"
        query = f"""{self._select()} {self._base_from()}
            LEFT JOIN sgi_user_accounts decision_author ON decision_author.user_id=submitted.decision_author_user_id
            WHERE {' AND '.join(conditions)}
            ORDER BY {time_col} {direction}, submitted.certificate_id {direction}
            LIMIT %(limit)s"""
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as db:
                db.execute(query, params)
                rows = list(db.fetchall())
        has_more = len(rows) > page_size
        rows = rows[:page_size]
        items = [self._certificate_item(row, include_rejection=rejected) for row in rows]
        next_cursor = None
        if has_more and rows:
            last_col = rows[-1]["decided_at"] if rejected else rows[-1]["submitted_at"]
            next_cursor = encode_cursor({"actor": account.user_id, "report_type": report_type, "filters": filters, "course_ids": list(course_ids), "reference_at": reference_at, "last": [last_col, rows[-1]["certificate_id"]]})
        return ReportPage(items=items, page_size=page_size, has_more=has_more, next_cursor=next_cursor, reference_at=reference_at, filters=filters, order=order, report_type=report_type, metric_name="PAGE_ITEMS", metric_unit="CERTIFICATES", metric_value=len(items))

    def list_report(self, account: UserAccount, report_type: str, filters: dict[str, Any], course_ids: tuple[str, ...], page_size: int, cursor: str | None, order: list[str], *, rejected: bool = False, reference_at: datetime | None = None) -> ReportPage:
        return self._rows(account=account, report_type=report_type, filters=filters, course_ids=course_ids, page_size=page_size, cursor=cursor, order=order, rejected=rejected, reference_at=reference_at)

    def list_history(self, account: UserAccount, filters: dict[str, Any], course_ids: tuple[str, ...], page_size: int, cursor: str | None) -> ReportPage:
        return self._rows(account=account, report_type="STUDENT_CERTIFICATE_HISTORY", filters=filters, course_ids=course_ids, page_size=page_size, cursor=cursor, order=["submitted_at:desc", "certificate_id:desc"], student_id=account.user_id)

    def list_context(self, account: UserAccount, certificate_id: str, filters: dict[str, Any], course_ids: tuple[str, ...], page_size: int, cursor: str | None) -> tuple[dict[str, Any], ReportPage]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as db:
                db.execute(self._select() + " " + self._base_from() + " LEFT JOIN sgi_user_accounts decision_author ON decision_author.user_id=submitted.decision_author_user_id WHERE submitted.certificate_id=%(certificate_id)s AND submitted.course_id=ANY(%(course_ids)s)", {"certificate_id": certificate_id, "course_ids": list(course_ids)})
                current = db.fetchone()
        if current is None:
            raise ReportResourceNotFoundError("Certificado não encontrado.")
        context_page = self._rows(account=account, report_type="VALIDATOR_STUDENT_CONTEXT", filters=filters, course_ids=(str(current["course_id"]),), page_size=page_size, cursor=cursor, order=["submitted_at:desc", "certificate_id:desc"], student_id=str(current["user_id"]))
        filtered_items = [item for item in context_page.items if item["certificate_id"] != certificate_id]
        context_page = ReportPage(items=filtered_items, page_size=context_page.page_size, has_more=context_page.has_more, next_cursor=context_page.next_cursor, reference_at=context_page.reference_at, filters=context_page.filters, order=context_page.order, report_type=context_page.report_type, metric_name=context_page.metric_name, metric_unit=context_page.metric_unit, metric_value=len(filtered_items))
        current_item = self._certificate_item(current)
        return current_item, context_page

    def directory(self, account: UserAccount, *, q: str | None, course_id: str | None, course_ids: tuple[str, ...], page_size: int, cursor: str | None) -> ReportPage:
        filters = {"q": q, "course_id": course_id, "page_size": page_size}
        reference_at = datetime.now(UTC)
        cursor_payload = decode_cursor(cursor) if cursor else None
        if cursor_payload:
            if cursor_payload.get("actor") != account.user_id or cursor_payload.get("filters") != filters or cursor_payload.get("report_type") != "STUDENT_HOURS_DIRECTORY":
                raise InvalidReportQueryError("Cursor incompatível com a consulta.", code="INVALID_CURSOR")
            reference_at = datetime.fromisoformat(str(cursor_payload["reference_at"]).replace("Z", "+00:00"))
        conditions = ["profile.course_id = ANY(%(course_ids)s)", "course.active=TRUE"]
        params: dict[str, Any] = {"course_ids": list(course_ids), "limit": page_size + 1}
        if q:
            conditions.append("(account.name ILIKE %(q)s ESCAPE '!' OR profile.enrollment ILIKE %(q)s ESCAPE '!')")
            params["q"] = "%" + q.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        if course_id:
            conditions.append("profile.course_id=%(course_id)s")
            params["course_id"] = course_id
        if cursor_payload:
            last = cursor_payload.get("last")
            conditions.append("(account.name, profile.enrollment, profile.course_id, profile.user_id) > (%(last_name)s, %(last_enrollment)s, %(last_course)s, %(last_user)s)")
            params.update(dict(zip(("last_name", "last_enrollment", "last_course", "last_user"), last)))
        query = f"""SELECT profile.user_id AS student_id, account.name, profile.enrollment, course.course_id, course.code, course.name AS course_name
            FROM sgi_academic_profiles profile
            INNER JOIN sgi_user_accounts account ON account.user_id=profile.user_id
            INNER JOIN sgi_courses course ON course.course_id=profile.course_id
            WHERE {' AND '.join(conditions)}
            ORDER BY account.name ASC, profile.enrollment ASC, profile.course_id ASC, profile.user_id ASC
            LIMIT %(limit)s"""
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as db:
                db.execute(query, params)
                rows = list(db.fetchall())
        has_more = len(rows) > page_size
        rows = rows[:page_size]
        items = [{"student_id": str(row["student_id"]), "name": str(row["name"]), "enrollment": str(row["enrollment"]), "course": {"course_id": str(row["course_id"]), "code": str(row["code"]), "name": str(row["course_name"])}} for row in rows]
        next_cursor = None
        if has_more and rows:
            last = rows[-1]
            next_cursor = encode_cursor({"actor": account.user_id, "report_type": "STUDENT_HOURS_DIRECTORY", "filters": filters, "reference_at": reference_at, "last": [last["name"], last["enrollment"], last["course_id"], last["student_id"]]})
        return ReportPage(items=items, page_size=page_size, has_more=has_more, next_cursor=next_cursor, reference_at=reference_at, filters=filters, order=["name:asc", "enrollment:asc", "course_id:asc", "student_id:asc"], report_type="STUDENT_HOURS_DIRECTORY", metric_name="PAGE_ITEMS", metric_unit="STUDENTS", metric_value=len(items))

    def hours(self, account: UserAccount, *, student_id: str, course_id: str, filters: dict[str, Any], course_ids: tuple[str, ...], page_size: int, cursor: str | None, report_type: str = "STUDENT_HOURS_SCOPED", reference_at: datetime | None = None) -> dict[str, Any]:
        if course_id not in course_ids:
            raise ReportResourceNotFoundError("Recurso não encontrado.")
        page = self._rows(account=account, report_type=report_type, filters=filters, course_ids=(course_id,), page_size=page_size, cursor=cursor, order=["submitted_at:desc", "certificate_id:desc"], student_id=student_id, reference_at=reference_at)
        summary_filters = dict(filters)
        summary_filters["page_size"] = 100
        all_items: list[dict[str, Any]] = []
        summary_cursor: str | None = None
        while True:
            all_rows = self._rows(account=account, report_type=report_type, filters=summary_filters, course_ids=(course_id,), page_size=100, cursor=summary_cursor, order=["submitted_at:desc", "certificate_id:desc"], student_id=student_id, reference_at=reference_at)
            all_items.extend(all_rows.items)
            if not all_rows.has_more:
                break
            summary_cursor = all_rows.next_cursor
        hours_items = [self._hours_item(item) for item in all_items]
        declared = sum(int(item["declared_hours"]) for item in hours_items)
        approved = sum(int(item["approved_hours"]) for item in hours_items)
        calculated_values = [item["calculated_hours"] for item in hours_items]
        complete = all(value is not None for value in calculated_values)
        calculated = sum(int(value) for value in calculated_values) if complete else None
        awaiting = sum(int(item["approved_hours"]) for item in hours_items if item["institutional_status"] == "AGUARDANDO_CONFIRMACAO_IDUFF")
        confirmed = sum(int(item["approved_hours"]) for item in hours_items if item["institutional_status"] == "CONFIRMADO_ACADEMICAMENTE")
        refused = sum(int(item["declared_hours"]) for item in hours_items if item["docente_status"] == "RECUSADO")
        student = {"user_id": student_id, "name": all_items[0]["student"]["name"] if all_items else "", "enrollment": all_items[0]["student"]["enrollment"] if all_items else ""}
        course = all_items[0]["course"] if all_items else {"course_id": course_id, "code": "", "name": ""}
        return {"student": student, "course": course, "summary": {"calculation_status": "COMPLETE" if complete else "INCONCLUSIVE", "declared_hours": declared, "calculated_hours": calculated, "approved_hours": approved, "refused_hours": refused, "institutional": {"awaiting_iduff_hours": awaiting, "confirmed_hours": confirmed}, "limitations": [] if complete else [{"code": "RULE_SNAPSHOT_INCOMPLETE", "message": "Não há snapshot suficiente para calcular todas as contribuições históricas."}]}, "items": [self._hours_item(item) for item in page.items], "page": {"page_size": page.page_size, "has_more": page.has_more, "next_cursor": page.next_cursor}, "query_definition": {"report_type": report_type, "filters": filters, "order": page.order, "reference_at": _utc(page.reference_at)}, "metric": {"name": "APPROVED_HOURS", "unit": "HOURS", "value": approved}}

    def low_workload_students(
        self,
        account: UserAccount,
        *,
        filters: dict[str, Any],
        course_ids: tuple[str, ...],
        page_size: int,
        cursor: str | None,
        reference_at: datetime | None = None,
    ) -> ReportPage:
        report_type = "LOW_WORKLOAD_STUDENTS"
        reference_at, last_key = _strict_report_cursor(
            cursor,
            account=account,
            report_type=report_type,
            filters=filters,
            course_ids=course_ids,
            key_fields=(
                ("missing_hours", (int, type(None))),
                ("name", str),
                ("enrollment", str),
                ("student_id", str),
            ),
            reference_at_override=reference_at,
        )
        params: dict[str, Any] = {
            "course_id": filters["course_id"],
            "grade_id": filters.get("grade_id"),
            "rule_version_id": filters.get("rule_version_id"),
            "student_id": filters.get("_student_id"),
            "include_meets": bool(filters.get("_include_meets")),
            "q": (
                "%"
                + str(filters["q"]).replace("!", "!!").replace("%", "!%").replace("_", "!_")
                + "%"
                if filters.get("q")
                else None
            ),
            "reference_at": reference_at,
            "has_cursor": last_key is not None,
            "last_missing_hours": last_key.get("missing_hours") if last_key else None,
            "last_name": last_key.get("name") if last_key else None,
            "last_enrollment": last_key.get("enrollment") if last_key else None,
            "last_student_id": last_key.get("student_id") if last_key else None,
            "limit": page_size + 1,
        }
        query = """
            WITH profiles AS (
                SELECT profile.user_id AS student_id, account.name, profile.enrollment,
                       profile.course_id, course.code AS course_code, course.name AS course_name,
                       profile.grade_id, grade.name AS grade_name
                FROM sgi_academic_profiles profile
                JOIN sgi_user_accounts account ON account.user_id = profile.user_id
                JOIN sgi_courses course ON course.course_id = profile.course_id AND course.active = TRUE
                JOIN sgi_curriculum_grades grade
                  ON grade.grade_id = profile.grade_id AND grade.course_id = profile.course_id
                WHERE profile.course_id = %(course_id)s
                  AND profile.academic_status = 'ATIVO'
                  AND (%(student_id)s::text IS NULL OR profile.user_id = %(student_id)s::text)
                  AND (%(grade_id)s::text IS NULL OR profile.grade_id = %(grade_id)s::text)
                  AND (%(q)s::text IS NULL OR account.name ILIKE %(q)s::text ESCAPE '!'
                       OR profile.enrollment ILIKE %(q)s::text ESCAPE '!')
            ), resolved AS (
                SELECT profile.*,
                       target.target_count, target.rule_version_id, target.version_number,
                       target.checksum, target.minimum_count, target.minimum_valid_count,
                       target.minimum_required_hours,
                       contribution.declared_hours, contribution.calculated_hours,
                       contribution.approved_hours, contribution.snapshots_complete,
                       contribution.contributing_versions
                FROM profiles profile
                LEFT JOIN LATERAL (
                    SELECT COUNT(DISTINCT version.rule_version_id)::integer AS target_count,
                           MIN(version.rule_version_id) AS rule_version_id,
                           MIN(version.version_number)::bigint AS version_number,
                           MIN(version.checksum) AS checksum,
                           COUNT(requirement.value) FILTER (
                               WHERE requirement.value->>'nature' = 'AC'
                           )::integer AS minimum_count,
                           COUNT(requirement.value) FILTER (
                               WHERE requirement.value->>'nature' = 'AC'
                                 AND jsonb_typeof(requirement.value->'required_hours') = 'number'
                                 AND (requirement.value->>'required_hours') ~ '^[0-9]+$'
                                 AND (requirement.value->>'required_hours')::integer > 0
                           )::integer AS minimum_valid_count,
                           MAX((requirement.value->>'required_hours')::integer) FILTER (
                               WHERE requirement.value->>'nature' = 'AC'
                                 AND jsonb_typeof(requirement.value->'required_hours') = 'number'
                                 AND (requirement.value->>'required_hours') ~ '^[0-9]+$'
                                 AND (requirement.value->>'required_hours')::integer > 0
                           )::integer AS minimum_required_hours
                    FROM sgi_academic_rule_versions version
                    LEFT JOIN LATERAL jsonb_array_elements(
                        CASE WHEN jsonb_typeof(version.canonical_content->'requirements') = 'array'
                             THEN version.canonical_content->'requirements' ELSE '[]'::jsonb END
                    ) requirement(value) ON TRUE
                    WHERE version.course_id = profile.course_id
                      AND version.grade_id = profile.grade_id
                      AND version.status = 'ACTIVE'
                      AND version.effective_from <= %(reference_at)s
                      AND (version.effective_to IS NULL OR version.effective_to > %(reference_at)s)
                ) target ON TRUE
                LEFT JOIN LATERAL (
                    SELECT COALESCE(SUM(revision.declared_hours), 0)::integer AS declared_hours,
                           CASE WHEN COALESCE(BOOL_AND(
                               jsonb_typeof(submitted.academic_calculation_snapshot) = 'object'
                               AND jsonb_typeof(submitted.academic_calculation_snapshot->'calculated_hours') = 'number'
                               AND (submitted.academic_calculation_snapshot->>'calculated_hours') ~ '^[0-9]+$'
                               AND submitted.academic_calculation_snapshot->'course'->>'course_id' = submitted.course_id
                               AND submitted.academic_calculation_snapshot->'grade'->>'grade_id' = submitted.grade_id
                               AND submitted.academic_rule_version_id IS NOT NULL
                               AND submitted.academic_rule_checksum IS NOT NULL
                               AND contribution_version.rule_version_id IS NOT NULL
                               AND contribution_version.checksum = submitted.academic_rule_checksum
                               AND CASE
                                   WHEN jsonb_typeof(submitted.academic_calculation_snapshot->'calculation_parameters'->'rule_version_number') = 'number'
                                    AND (submitted.academic_calculation_snapshot->'calculation_parameters'->>'rule_version_number') ~ '^[0-9]+$'
                                   THEN (submitted.academic_calculation_snapshot->'calculation_parameters'->>'rule_version_number')::numeric = contribution_version.version_number
                                   ELSE FALSE END
                           ), TRUE)
                           THEN COALESCE(SUM(CASE
                               WHEN jsonb_typeof(submitted.academic_calculation_snapshot->'calculated_hours') = 'number'
                                AND (submitted.academic_calculation_snapshot->>'calculated_hours') ~ '^[0-9]+$'
                               THEN (submitted.academic_calculation_snapshot->>'calculated_hours')::integer
                               ELSE 0 END), 0)::integer
                           ELSE NULL END AS calculated_hours,
                           COALESCE(SUM(CASE WHEN submitted.docente_status IN ('VALIDADO','VALIDADO_PARCIAL')
                                             THEN submitted.homologated_hours ELSE 0 END), 0)::integer AS approved_hours,
                            COALESCE(BOOL_AND(
                                jsonb_typeof(submitted.academic_calculation_snapshot) = 'object'
                                AND jsonb_typeof(submitted.academic_calculation_snapshot->'declared_hours') = 'number'
                                AND (submitted.academic_calculation_snapshot->>'declared_hours') ~ '^[0-9]+$'
                                AND jsonb_typeof(submitted.academic_calculation_snapshot->'calculated_hours') = 'number'
                                AND (submitted.academic_calculation_snapshot->>'calculated_hours') ~ '^[0-9]+$'
                                AND submitted.academic_calculation_snapshot->'course'->>'course_id' = submitted.course_id
                               AND submitted.academic_calculation_snapshot->'grade'->>'grade_id' = submitted.grade_id
                               AND submitted.academic_rule_version_id IS NOT NULL
                               AND submitted.academic_rule_checksum IS NOT NULL
                               AND contribution_version.rule_version_id IS NOT NULL
                               AND contribution_version.checksum = submitted.academic_rule_checksum
                               AND CASE
                                   WHEN jsonb_typeof(submitted.academic_calculation_snapshot->'calculation_parameters'->'rule_version_number') = 'number'
                                    AND (submitted.academic_calculation_snapshot->'calculation_parameters'->>'rule_version_number') ~ '^[0-9]+$'
                                   THEN (submitted.academic_calculation_snapshot->'calculation_parameters'->>'rule_version_number')::numeric = contribution_version.version_number
                                   ELSE FALSE END
                           ), TRUE) AS snapshots_complete,
                           COALESCE(JSONB_AGG(DISTINCT jsonb_build_object(
                               'version_id', submitted.academic_rule_version_id,
                               'checksum', submitted.academic_rule_checksum
                           )) FILTER (WHERE submitted.docente_status IN ('VALIDADO','VALIDADO_PARCIAL')),
                           '[]'::jsonb) AS contributing_versions
                    FROM sgi_submitted_certificates submitted
                    JOIN sgi_certificate_revisions revision
                      ON revision.revision_id = submitted.current_revision_id
                    LEFT JOIN sgi_academic_rule_versions contribution_version
                      ON contribution_version.rule_version_id = submitted.academic_rule_version_id
                    WHERE submitted.user_id = profile.student_id
                      AND submitted.course_id = profile.course_id
                      AND submitted.grade_id = profile.grade_id
                      AND revision.category_nature = 'AC'
                      AND submitted.submitted_at <= %(reference_at)s
                ) contribution ON TRUE
            ), classified AS (
                SELECT resolved.*,
                       CASE WHEN target_count = 1 AND minimum_count = 1 AND minimum_valid_count = 1 AND snapshots_complete
                            THEN GREATEST(minimum_required_hours - approved_hours, 0) END AS missing_hours,
                       CASE WHEN target_count <> 1 THEN 'INCONCLUSIVE'
                            WHEN minimum_count <> 1 OR minimum_valid_count <> 1 OR NOT snapshots_complete THEN 'INCONCLUSIVE'
                            WHEN approved_hours < minimum_required_hours THEN 'BELOW_EXPECTED'
                            ELSE 'MEETS_WORKLOAD' END AS classification
                FROM resolved
                WHERE (%(rule_version_id)s::text IS NULL OR
                       (target_count = 1 AND rule_version_id = %(rule_version_id)s::text))
            ), eligible AS (
                SELECT * FROM classified
                 WHERE classification <> 'MEETS_WORKLOAD' OR %(include_meets)s::boolean
            ), cursor_meta AS (
                SELECT (NOT %(has_cursor)s::boolean OR EXISTS (
                    SELECT 1 FROM eligible item
                    WHERE item.missing_hours IS NOT DISTINCT FROM %(last_missing_hours)s::integer
                      AND item.name = %(last_name)s::text
                      AND item.enrollment = %(last_enrollment)s::text
                      AND item.student_id = %(last_student_id)s::text
                )) AS cursor_valid
            )
            SELECT page.*, cursor_meta.cursor_valid
            FROM cursor_meta
            LEFT JOIN LATERAL (
                SELECT eligible.*
                FROM eligible
                WHERE cursor_meta.cursor_valid AND (
                    NOT %(has_cursor)s::boolean OR
                    (%(last_missing_hours)s::integer IS NOT NULL AND
                      (eligible.missing_hours IS NULL OR eligible.missing_hours < %(last_missing_hours)s::integer)) OR
                    eligible.missing_hours IS NOT DISTINCT FROM %(last_missing_hours)s::integer AND
                      (eligible.name, eligible.enrollment, eligible.student_id) >
                      (%(last_name)s::text, %(last_enrollment)s::text, %(last_student_id)s::text)
                )
                ORDER BY missing_hours DESC NULLS LAST, name ASC, enrollment ASC, student_id ASC
                LIMIT %(limit)s
            ) page ON TRUE
            ORDER BY page.missing_hours DESC NULLS LAST, page.name ASC,
                     page.enrollment ASC, page.student_id ASC
        """
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as db:
                db.execute(query, params)
                rows = list(db.fetchall())
        if rows and not rows[0]["cursor_valid"]:
            raise InvalidReportQueryError("Cursor não pertence ao resultado atual.", code="INVALID_CURSOR")
        rows = [row for row in rows if row.get("student_id") is not None]
        has_more = len(rows) > page_size
        rows = rows[:page_size]
        items = [self._low_workload_item(row) for row in rows]
        next_cursor = None
        if has_more and rows:
            last = rows[-1]
            next_cursor = encode_cursor({
                "actor": account.user_id,
                "report_type": report_type,
                "filters": filters,
                "course_ids": list(course_ids),
                "reference_at": reference_at,
                "key_schema": f"{report_type}:v1",
                "last_key": {
                    "missing_hours": last["missing_hours"],
                    "name": last["name"],
                    "enrollment": last["enrollment"],
                    "student_id": last["student_id"],
                },
            })
        return ReportPage(
            items=items, page_size=page_size, has_more=has_more,
            next_cursor=next_cursor, reference_at=reference_at, filters=filters,
            order=["missing_hours:desc", "name:asc", "enrollment:asc", "student_id:asc"],
            report_type=report_type, metric_name="BELOW_EXPECTED_STUDENTS", metric_unit="STUDENTS",
            metric_value=sum(item["classification"] == "BELOW_EXPECTED" for item in items),
        )

    def hours_by_category(
        self,
        account: UserAccount,
        *,
        filters: dict[str, Any],
        course_ids: tuple[str, ...],
        page_size: int,
        cursor: str | None,
        reference_at: datetime | None = None,
    ) -> ReportPage:
        report_type = "HOURS_BY_CATEGORY"
        key_fields = (
            ("course_id", str),
            ("grade_id", (str, type(None))),
            ("rule_version_id", (str, type(None))),
            ("category_id", (str, type(None))),
            ("subcategory_id", (str, type(None))),
        )
        reference_at, last_key = _strict_report_cursor(
            cursor, account=account, report_type=report_type, filters=filters,
            course_ids=course_ids, key_fields=key_fields,
            reference_at_override=reference_at,
        )
        params: dict[str, Any] = {
            **filters,
            "student_id": filters.get("_student_id"),
            "reference_semester": filters.get("_reference_semester"),
            "reference_at": reference_at,
            "has_cursor": last_key is not None,
            "last_course_id": last_key.get("course_id") if last_key else None,
            "last_grade_id": last_key.get("grade_id") if last_key else None,
            "last_rule_version_id": last_key.get("rule_version_id") if last_key else None,
            "last_category_id": last_key.get("category_id") if last_key else None,
            "last_subcategory_id": last_key.get("subcategory_id") if last_key else None,
            "limit": page_size + 1,
        }
        query = """
            WITH contributions AS (
                SELECT submitted.course_id, course.code AS course_code, course.name AS course_name,
                       submitted.grade_id, grade.name AS grade_name,
                       submitted.academic_rule_version_id AS rule_version_id,
                       submitted.academic_rule_checksum AS rule_checksum,
                       version.version_number,
                       COALESCE(submitted.final_category_id, revision.category_id) AS category_id,
                       COALESCE(submitted.final_subtype, revision.subtype) AS subcategory_id,
                       revision.declared_hours,
                       submitted.academic_calculation_snapshot AS snapshot,
                       submitted.homologated_hours,
                       submitted.docente_status,
                       submitted.decided_at,
                       submitted.final_category_id, submitted.final_subtype,
                       jsonb_typeof(submitted.academic_calculation_snapshot) = 'object'
                         AND submitted.academic_calculation_snapshot->'course'->>'course_id' = submitted.course_id
                         AND submitted.academic_calculation_snapshot->'grade'->>'grade_id' = submitted.grade_id
                         AND submitted.academic_rule_version_id IS NOT NULL
                         AND submitted.academic_rule_checksum IS NOT NULL
                         AND version.rule_version_id IS NOT NULL
                         AND version.checksum = submitted.academic_rule_checksum
                         AND CASE
                             WHEN jsonb_typeof(submitted.academic_calculation_snapshot->'calculation_parameters'->'rule_version_number') = 'number'
                              AND (submitted.academic_calculation_snapshot->'calculation_parameters'->>'rule_version_number') ~ '^[0-9]+$'
                             THEN (submitted.academic_calculation_snapshot->'calculation_parameters'->>'rule_version_number')::numeric = version.version_number
                             ELSE FALSE END AS snapshot_valid,
                       (submitted.final_category_id IS NOT NULL AND
                         (submitted.final_category_id IS DISTINCT FROM submitted.academic_calculation_snapshot->'category'->>'category_id'
                          OR submitted.final_subtype IS DISTINCT FROM submitted.academic_calculation_snapshot->'subcategory'->>'subcategory_id')) AS changed_by_teacher,
                        (submitted.academic_rule_version_id IS NULL
                         OR submitted.academic_rule_checksum IS NULL
                         OR version.rule_version_id IS NULL
                         OR version.checksum IS DISTINCT FROM submitted.academic_rule_checksum
                         OR jsonb_typeof(submitted.academic_calculation_snapshot) IS DISTINCT FROM 'object'
                         OR (submitted.decided_at IS NOT NULL AND submitted.final_category_id IS NULL)) AS legacy_inconclusive
                FROM sgi_submitted_certificates submitted
                JOIN sgi_certificate_revisions revision ON revision.revision_id = submitted.current_revision_id
                JOIN sgi_courses course ON course.course_id = submitted.course_id AND course.active = TRUE
                JOIN sgi_curriculum_grades grade
                  ON grade.grade_id = submitted.grade_id AND grade.course_id = submitted.course_id
                LEFT JOIN sgi_academic_rule_versions version
                  ON version.rule_version_id = submitted.academic_rule_version_id
                WHERE submitted.course_id = %(course_id)s
                  AND revision.category_nature = 'AC'
                  AND submitted.submitted_at <= %(reference_at)s
                  AND (%(student_id)s::text IS NULL OR submitted.user_id = %(student_id)s::text)
                  AND (%(reference_semester)s::text IS NULL OR revision.reference_semester = %(reference_semester)s::text)
                  AND (%(grade_id)s::text IS NULL OR submitted.grade_id = %(grade_id)s::text)
                  AND (%(rule_version_id)s::text IS NULL OR submitted.academic_rule_version_id = %(rule_version_id)s::text)
                  AND (%(category_id)s::text IS NULL OR COALESCE(submitted.final_category_id, revision.category_id) = %(category_id)s::text)
                  AND (%(subcategory_id)s::text IS NULL OR COALESCE(submitted.final_subtype, revision.subtype) = %(subcategory_id)s::text)
            ), grouped AS (
                SELECT contribution.course_id, MIN(course_code) AS course_code,
                       MIN(course_name) AS course_name,
                       contribution.grade_id, MIN(grade_name) AS grade_name,
                       contribution.rule_version_id, MIN(version_number)::bigint AS version_number,
                       contribution.category_id, contribution.subcategory_id,
                       COUNT(*)::integer AS contributions_count,
                       SUM(declared_hours)::integer AS declared_hours,
                       CASE WHEN BOOL_OR(legacy_inconclusive OR changed_by_teacher OR NOT snapshot_valid)
                                  OR BOOL_OR(jsonb_typeof(snapshot->'calculated_hours') IS DISTINCT FROM 'number'
                                              OR NOT COALESCE((snapshot->>'calculated_hours') ~ '^[0-9]+$', FALSE))
                            THEN NULL
                            ELSE SUM(CASE
                                WHEN jsonb_typeof(snapshot->'calculated_hours') = 'number'
                                 AND (snapshot->>'calculated_hours') ~ '^[0-9]+$'
                                THEN (snapshot->>'calculated_hours')::integer
                                ELSE 0 END)::integer END AS calculated_hours,
                       SUM(CASE WHEN docente_status IN ('VALIDADO','VALIDADO_PARCIAL')
                                THEN homologated_hours ELSE 0 END)::integer AS approved_hours,
                       BOOL_OR(legacy_inconclusive OR NOT snapshot_valid) AS has_legacy,
                       BOOL_OR(changed_by_teacher) AS has_changed,
                       COUNT(DISTINCT rule_checksum) FILTER (WHERE rule_checksum IS NOT NULL) AS checksum_count,
                       MIN(rule_checksum) AS rule_checksum,
                       COUNT(DISTINCT snapshot->'category'->>'name')
                         FILTER (WHERE snapshot->'category'->>'category_id' = contribution.category_id
                                  AND snapshot->'category'->>'name' IS NOT NULL) AS category_name_count,
                       MIN(snapshot->'category'->>'name')
                         FILTER (WHERE snapshot->'category'->>'category_id' = contribution.category_id) AS snapshot_category_name,
                       COUNT(DISTINCT snapshot->'subcategory'->>'name')
                         FILTER (WHERE snapshot->'subcategory'->>'subcategory_id' = contribution.subcategory_id
                                  AND snapshot->'subcategory'->>'name' IS NOT NULL) AS subcategory_name_count,
                       MIN(snapshot->'subcategory'->>'name')
                         FILTER (WHERE snapshot->'subcategory'->>'subcategory_id' = contribution.subcategory_id) AS snapshot_subcategory_name
                FROM contributions contribution
                GROUP BY contribution.course_id, contribution.grade_id,
                         contribution.rule_version_id, contribution.category_id,
                         contribution.subcategory_id
            ), decorated AS (
                SELECT grouped.*,
                       category_catalog.name AS catalog_category_name,
                       subcategory_catalog.name AS catalog_subcategory_name
                FROM grouped
                LEFT JOIN LATERAL (
                    SELECT CASE WHEN COUNT(DISTINCT name) = 1 THEN MIN(name) END AS name
                    FROM sgi_activity_categories category
                    WHERE category.course_id = grouped.course_id
                      AND category.category_id = grouped.category_id
                      AND (category.grade_id = grouped.grade_id OR category.grade_id IS NULL)
                ) category_catalog ON TRUE
                LEFT JOIN LATERAL (
                    SELECT CASE WHEN COUNT(DISTINCT name) = 1 THEN MIN(name) END AS name
                    FROM sgi_activity_subcategories subcategory
                    WHERE subcategory.course_id = grouped.course_id
                      AND subcategory.category_id = grouped.category_id
                      AND subcategory.subcategory_id = grouped.subcategory_id
                      AND (subcategory.grade_id = grouped.grade_id OR subcategory.grade_id IS NULL)
                ) subcategory_catalog ON TRUE
            ), cursor_meta AS (
                SELECT (NOT %(has_cursor)s::boolean OR EXISTS (
                    SELECT 1 FROM decorated item
                    WHERE item.course_id = %(last_course_id)s::text
                      AND item.grade_id IS NOT DISTINCT FROM %(last_grade_id)s::text
                      AND item.rule_version_id IS NOT DISTINCT FROM %(last_rule_version_id)s::text
                      AND item.category_id IS NOT DISTINCT FROM %(last_category_id)s::text
                      AND item.subcategory_id IS NOT DISTINCT FROM %(last_subcategory_id)s::text
                )) AS cursor_valid
            )
            SELECT page.*, cursor_meta.cursor_valid
            FROM cursor_meta
            LEFT JOIN LATERAL (
                SELECT decorated.* FROM decorated
                WHERE cursor_meta.cursor_valid AND (NOT %(has_cursor)s::boolean OR
                    ARRAY[decorated.course_id, decorated.grade_id, decorated.rule_version_id,
                          decorated.category_id, decorated.subcategory_id]
                    > ARRAY[%(last_course_id)s::text, %(last_grade_id)s::text, %(last_rule_version_id)s::text,
                            %(last_category_id)s::text, %(last_subcategory_id)s::text])
                ORDER BY course_id ASC, grade_id ASC NULLS LAST,
                         rule_version_id ASC NULLS LAST, category_id ASC NULLS LAST,
                         subcategory_id ASC NULLS LAST
                LIMIT %(limit)s
            ) page ON TRUE
            ORDER BY page.course_id ASC, page.grade_id ASC NULLS LAST,
                     page.rule_version_id ASC NULLS LAST, page.category_id ASC NULLS LAST,
                     page.subcategory_id ASC NULLS LAST
        """
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as db:
                db.execute(query, params)
                rows = list(db.fetchall())
        if rows and not rows[0]["cursor_valid"]:
            raise InvalidReportQueryError("Cursor não pertence ao resultado atual.", code="INVALID_CURSOR")
        rows = [row for row in rows if row.get("course_id") is not None]
        has_more = len(rows) > page_size
        rows = rows[:page_size]
        items = [self._hours_by_category_item(row) for row in rows]
        next_cursor = None
        if has_more and rows:
            last = rows[-1]
            next_cursor = encode_cursor({
                "actor": account.user_id, "report_type": report_type,
                "filters": filters, "course_ids": list(course_ids),
                "reference_at": reference_at,
                "key_schema": f"{report_type}:v1",
                "last_key": {field: last[field] for field, _ in key_fields},
            })
        return ReportPage(
            items=items, page_size=page_size, has_more=has_more,
            next_cursor=next_cursor, reference_at=reference_at, filters=filters,
            order=["course_id:asc", "grade_id:asc:nulls_last", "rule_version_id:asc:nulls_last", "category_id:asc:nulls_last", "subcategory_id:asc:nulls_last"],
            report_type=report_type, metric_name="APPROVED_HOURS", metric_unit="HOURS",
            metric_value=sum(int(item["totals"]["approved_hours"]) for item in items),
        )

    def advanced_analysis(
        self,
        account: UserAccount,
        *,
        report_type: str,
        filters: dict[str, Any],
        measures: list[str],
        course_ids: tuple[str, ...],
        page_size: int,
        cursor: str | None,
        reference_at: datetime | None = None,
    ) -> ReportPage:
        if report_type not in ADVANCED_REPORT_TYPES:
            raise InvalidReportQueryError("Tipo de análise inválido.")
        if not measures or any(measure not in ANALYTICAL_MEASURES for measure in measures):
            raise InvalidReportQueryError("Medidas inválidas.")

        if report_type == "PROJECT_HOURS":
            key_fields: tuple[tuple[str, type | tuple[type, ...]], ...] = (
                ("approved_hours", (int, type(None))),
                ("project_name", str),
            )
        elif report_type == "DIST_REFERENCE_SEMESTER":
            key_fields = (("reference_semester", str),)
        else:
            key_fields = (("scholarship_condition", str),)

        reference_at, last_key = _strict_report_cursor(
            cursor,
            account=account,
            report_type=report_type,
            filters=filters,
            course_ids=course_ids,
            key_fields=key_fields,
            reference_at_override=reference_at,
        )
        conditions = [
            "submitted.course_id = ANY(%(course_ids)s)",
            "revision.category_nature = 'AC'",
            "submitted.submitted_at <= %(reference_at)s",
        ]
        params: dict[str, Any] = {
            "course_ids": list(course_ids),
            "reference_at": reference_at,
        }
        filter_columns = (
            ("reference_semester", "revision.reference_semester"),
            ("course_id", "revision.course_id"),
            ("grade_id", "revision.grade_id"),
            ("category_id", "revision.category_id"),
            ("subcategory_id", "revision.subtype"),
            ("realization_month", "revision.realization_month"),
            ("realization_year", "revision.realization_year"),
            ("project_condition", "revision.project_condition"),
            ("project_name", "revision.project_name"),
            ("scholarship_condition", "revision.scholarship_condition"),
        )
        for key, column in filter_columns:
            if filters.get(key) is not None:
                conditions.append(f"{column} = %({key})s")
                params[key] = filters[key]
        if report_type == "PROJECT_HOURS":
            conditions.extend(
                [
                    "revision.project_condition = 'COM_PROJETO'",
                    "revision.project_name IS NOT NULL",
                ]
            )

        group_column = {
            "DIST_REFERENCE_SEMESTER": "reference_semester",
            "PROJECT_HOURS": "project_name",
            "SCHOLARSHIP_HOURS": "scholarship_condition",
        }[report_type]
        query = f"""
            WITH contributions AS (
                SELECT DISTINCT ON (revision.revision_id)
                       revision.revision_id,
                       revision.reference_semester,
                       revision.project_name,
                       revision.scholarship_condition,
                       revision.declared_hours,
                       revision.academic_rule_version_id AS rule_version_id,
                       revision.academic_rule_checksum AS rule_checksum,
                       revision.academic_calculation_snapshot AS snapshot,
                       submitted.docente_status,
                       submitted.homologated_hours,
                       rule_version.version_number,
                       COALESCE((
                           jsonb_typeof(revision.academic_calculation_snapshot) = 'object'
                           AND jsonb_typeof(revision.academic_calculation_snapshot->'declared_hours') = 'number'
                           AND (revision.academic_calculation_snapshot->>'declared_hours') ~ '^[0-9]+$'
                           AND jsonb_typeof(revision.academic_calculation_snapshot->'calculated_hours') = 'number'
                           AND (revision.academic_calculation_snapshot->>'calculated_hours') ~ '^[0-9]+$'
                           AND revision.academic_calculation_snapshot->'course'->>'course_id' = revision.course_id
                           AND revision.academic_calculation_snapshot->'grade'->>'grade_id' = revision.grade_id
                           AND revision.academic_rule_version_id IS NOT NULL
                           AND revision.academic_rule_checksum IS NOT NULL
                           AND rule_version.rule_version_id IS NOT NULL
                           AND rule_version.checksum = revision.academic_rule_checksum
                           AND jsonb_typeof(revision.academic_calculation_snapshot->'calculation_parameters'->'rule_version_number') = 'number'
                           AND (revision.academic_calculation_snapshot->'calculation_parameters'->>'rule_version_number') ~ '^[0-9]+$'
                           AND (revision.academic_calculation_snapshot->'calculation_parameters'->>'rule_version_number')::numeric = rule_version.version_number
                       ), FALSE) AS snapshot_valid,
                       CASE
                           WHEN jsonb_typeof(revision.academic_calculation_snapshot->'calculated_hours') = 'number'
                            AND (revision.academic_calculation_snapshot->>'calculated_hours') ~ '^[0-9]+$'
                           THEN (revision.academic_calculation_snapshot->>'calculated_hours')::integer
                           ELSE NULL
                       END AS calculated_hours
                FROM sgi_submitted_certificates submitted
                JOIN sgi_certificate_revisions revision
                  ON revision.revision_id = submitted.current_revision_id
                JOIN sgi_courses course
                  ON course.course_id = revision.course_id AND course.active = TRUE
                JOIN sgi_curriculum_grades grade
                  ON grade.grade_id = revision.grade_id
                 AND grade.course_id = revision.course_id
                 AND grade.active = TRUE
                LEFT JOIN sgi_academic_rule_versions rule_version
                  ON rule_version.rule_version_id = revision.academic_rule_version_id
                WHERE {" AND ".join(conditions)}
                ORDER BY revision.revision_id, submitted.submitted_at DESC
            ), grouped AS (
                SELECT {group_column} AS group_value,
                       COUNT(*)::integer AS contributions_count,
                       SUM(declared_hours)::integer AS declared_hours,
                       SUM(calculated_hours)::integer AS calculated_hours,
                       SUM(CASE WHEN docente_status IN ('VALIDADO', 'VALIDADO_PARCIAL')
                                THEN homologated_hours ELSE 0 END)::integer AS approved_hours,
                       BOOL_AND(snapshot_valid) AS snapshots_complete,
                       COUNT(DISTINCT (rule_version_id, rule_checksum))
                           FILTER (WHERE rule_version_id IS NOT NULL AND rule_checksum IS NOT NULL) AS version_count,
                       COALESCE(
                           JSONB_AGG(DISTINCT jsonb_build_object(
                               'version_id', rule_version_id,
                               'checksum', rule_checksum
                           )) FILTER (WHERE rule_version_id IS NOT NULL AND rule_checksum IS NOT NULL),
                           '[]'::jsonb
                       ) AS versions
                FROM contributions
                GROUP BY {group_column}
            )
            SELECT * FROM grouped
        """
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as db:
                db.execute(query, params)
                rows = list(db.fetchall())

        items = [
            self._advanced_analysis_item(report_type, row, measures=measures)
            for row in rows
        ]
        if report_type == "PROJECT_HOURS":
            items.sort(
                key=lambda item: (
                    item.get("approved_hours") is None,
                    -(item.get("approved_hours") or 0),
                    str(item["project_name"]),
                )
            )
            order = ["approved_hours:desc:nulls_last", "project_name:asc"]
        elif report_type == "DIST_REFERENCE_SEMESTER":
            items.sort(key=lambda item: str(item["reference_semester"]))
            order = ["reference_semester:asc"]
        else:
            enum_order = {value: index for index, value in enumerate(SCHOLARSHIP_CONDITIONS)}
            items.sort(key=lambda item: enum_order.get(str(item["scholarship_condition"]), len(enum_order)))
            order = ["COM_BOLSA:asc", "SEM_BOLSA:asc", "DESCONHECIDO:asc"]

        if last_key is not None:
            last_tuple = tuple(last_key[field] for field, _ in key_fields)
            matching_index = next(
                (
                    index
                    for index, item in enumerate(items)
                    if self._advanced_item_key(report_type, item) == last_tuple
                ),
                None,
            )
            if matching_index is None:
                raise InvalidReportQueryError("Cursor não pertence ao resultado atual.", code="INVALID_CURSOR")
            items = items[matching_index + 1 :]

        has_more = len(items) > page_size
        page_items = items[:page_size]
        next_cursor = None
        if has_more and page_items:
            last_item = page_items[-1]
            last_values = self._advanced_item_key(report_type, last_item)
            next_cursor = encode_cursor(
                {
                    "actor": account.user_id,
                    "report_type": report_type,
                    "filters": filters,
                    "course_ids": list(course_ids),
                    "reference_at": reference_at,
                    "key_schema": f"{report_type}:v1",
                    "last_key": {
                        field: last_values[index]
                        for index, (field, _) in enumerate(key_fields)
                    },
                }
            )
        return ReportPage(
            items=page_items,
            page_size=page_size,
            has_more=has_more,
            next_cursor=next_cursor,
            reference_at=reference_at,
            filters=filters,
            order=order,
            report_type=report_type,
            metric_name="PAGE_ITEMS",
            metric_unit="ROWS",
            metric_value=len(page_items),
        )

    @staticmethod
    def _advanced_item_key(report_type: str, item: dict[str, Any]) -> tuple[Any, ...]:
        if report_type == "PROJECT_HOURS":
            return (item.get("approved_hours"), str(item["project_name"]))
        if report_type == "DIST_REFERENCE_SEMESTER":
            return (str(item["reference_semester"]),)
        return (str(item["scholarship_condition"]),)

    @staticmethod
    def _advanced_analysis_item(
        report_type: str,
        row: dict[str, Any],
        *,
        measures: list[str],
    ) -> dict[str, Any]:
        versions = sorted(
            [dict(version) for version in (row["versions"] or [])],
            key=lambda version: (str(version.get("version_id")), str(version.get("checksum"))),
        )
        limitations: list[dict[str, str]] = []
        if int(row["version_count"] or 0) > 1:
            limitations.append(
                {
                    "code": "MIXED_RULE_VERSIONS",
                    "message": "O grupo reúne contribuições de versões ou checksums de regra diferentes.",
                }
            )
        if not bool(row["snapshots_complete"]):
            limitations.append(
                {
                    "code": "RULE_SNAPSHOT_INCOMPLETE",
                    "message": "Há contribuição sem snapshot acadêmico íntegro e verificável.",
                }
            )
        group_value = row["group_value"]
        if report_type == "SCHOLARSHIP_HOURS" and group_value not in SCHOLARSHIP_CONDITIONS:
            limitations.append(
                {
                    "code": "SCHOLARSHIP_CONDITION_INCONCLUSIVE",
                    "message": "A condição de bolsa não é um dos valores canônicos.",
                }
            )
        item: dict[str, Any] = {
            "calculation_status": "INCONCLUSIVE" if limitations else "COMPLETE",
            "availability": "PRESENT",
            "limitations": sorted(limitations, key=lambda limitation: (limitation["code"], limitation["message"])),
            "rule_context": {"versions": versions},
        }
        if report_type == "DIST_REFERENCE_SEMESTER":
            item["reference_semester"] = str(group_value)
        elif report_type == "PROJECT_HOURS":
            item["project_name"] = str(group_value)
        else:
            item["scholarship_condition"] = group_value
        for measure in measures:
            item[measure] = None if limitations else int(row[measure])
        return item

    @staticmethod
    def _low_workload_item(row: dict[str, Any]) -> dict[str, Any]:
        limitations: list[dict[str, str]] = []
        if int(row["target_count"]) != 1:
            limitations.append({"code": "ACTIVE_RULE_NOT_UNIQUE", "message": "Não existe uma única versão ativa aplicável na data de referência."})
        elif int(row["minimum_count"]) != 1 or int(row["minimum_valid_count"]) != 1:
            limitations.append({"code": "AC_MINIMUM_NOT_AUTHORITATIVE", "message": "A carga mínima AC da versão-alvo não é única e válida."})
        if not bool(row["snapshots_complete"]):
            limitations.append({"code": "HISTORICAL_SNAPSHOT_INCOMPLETE", "message": "Há contribuição histórica sem atribuição íntegra de versão."})
        target_rule = None
        if int(row["target_count"]) == 1:
            target_rule = {
                "version_id": str(row["rule_version_id"]),
                "version_number": int(row["version_number"]),
                "checksum": str(row["checksum"]),
            }
        return {
            "student": {"user_id": str(row["student_id"]), "name": str(row["name"]), "enrollment": str(row["enrollment"])},
            "course": {"course_id": str(row["course_id"]), "code": str(row["course_code"]), "name": str(row["course_name"])},
            "grade": {"grade_id": str(row["grade_id"]), "name": str(row["grade_name"])},
            "target_rule": target_rule,
            "contributing_rule_versions": list(row["contributing_versions"] or []),
            "criterion": {
                "basis": "APPROVED_HOURS",
                "minimum_required_hours": row["minimum_required_hours"] if target_rule else None,
                "observed_approved_hours": int(row["approved_hours"]),
                "missing_hours": row["missing_hours"],
            },
            "totals": {
                "declared_hours": int(row["declared_hours"]),
                "calculated_hours": row["calculated_hours"],
                "approved_hours": int(row["approved_hours"]),
            },
            "classification": str(row["classification"]),
            "limitations": limitations,
        }

    @staticmethod
    def _hours_by_category_item(row: dict[str, Any]) -> dict[str, Any]:
        limitations: list[dict[str, str]] = []
        if bool(row["has_legacy"]):
            limitations.append({"code": "LEGACY_SNAPSHOT_INCOMPLETE", "message": "O grupo contém contribuição legada sem snapshot íntegro."})
        if bool(row["has_changed"]):
            limitations.append({"code": "CHANGED_BY_DOCENTE", "message": "A classificação final difere da classificação calculada no envio."})
        if int(row["checksum_count"]) > 1:
            limitations.append({"code": "RULE_CHECKSUM_CONFLICT", "message": "A mesma versão possui checksums históricos conflitantes neste grupo."})
        if int(row["category_name_count"]) > 1 or int(row["subcategory_name_count"]) > 1:
            limitations.append({"code": "HISTORICAL_LABEL_CONFLICT", "message": "Há rótulos históricos conflitantes para a mesma chave do grupo."})

        def label(snapshot_count: int, snapshot_name: Any, catalog_name: Any) -> tuple[str | None, str]:
            if snapshot_count == 1:
                return str(snapshot_name), "SNAPSHOT"
            if catalog_name is not None:
                return str(catalog_name), "CURRENT_CATALOG"
            return None, "UNAVAILABLE"

        category_name, category_source = label(int(row["category_name_count"]), row["snapshot_category_name"], row["catalog_category_name"])
        subcategory_name, subcategory_source = label(int(row["subcategory_name_count"]), row["snapshot_subcategory_name"], row["catalog_subcategory_name"])
        classification = "LEGACY_INCONCLUSIVE" if row["has_legacy"] else ("CHANGED_BY_DOCENTE" if row["has_changed"] else "UNCHANGED")
        return {
            "group_key": {
                "course_id": str(row["course_id"]), "grade_id": row["grade_id"],
                "rule_version_id": row["rule_version_id"], "category_id": row["category_id"],
                "subcategory_id": row["subcategory_id"],
            },
            "course": {"course_id": str(row["course_id"]), "code": str(row["course_code"]), "name": str(row["course_name"])},
            "grade": {"grade_id": str(row["grade_id"]), "name": str(row["grade_name"])} if row["grade_id"] else None,
            "rule_snapshot": {
                "version_id": str(row["rule_version_id"]),
                "version_number": int(row["version_number"]),
                "checksum": str(row["rule_checksum"]),
            } if row["rule_version_id"] and int(row["checksum_count"]) == 1 and row["version_number"] is not None else None,
            "category": {"category_id": row["category_id"], "name": category_name, "label_source": category_source} if row["category_id"] else None,
            "subcategory": {"subcategory_id": row["subcategory_id"], "name": subcategory_name, "label_source": subcategory_source} if row["subcategory_id"] else None,
            "classification_status": classification,
            "calculation_status": "INCONCLUSIVE" if limitations else "COMPLETE",
            "totals": {"declared_hours": int(row["declared_hours"]), "calculated_hours": row["calculated_hours"], "approved_hours": int(row["approved_hours"])},
            "contributions_count": int(row["contributions_count"]),
            "limitations": limitations,
        }

    @staticmethod
    def _certificate_item(row: dict[str, Any], *, include_rejection: bool = False) -> dict[str, Any]:
        item = {"certificate_id": str(row["certificate_id"]), "current_revision_id": str(row["revision_id"]), "revision_number": int(row["revision_number"]), "student": {"user_id": str(row["user_id"]), "name": str(row["student_name"]), "enrollment": str(row["student_enrollment"])}, "course": {"course_id": str(row["course_id"]), "code": str(row["course_code"]), "name": str(row["course_name"])}, "grade": {"grade_id": str(row["grade_id"]), "name": str(row["grade_name"])}, "category": {"category_id": str(row["category_id"]), "nature": "AC", "subtype": row["subtype"]}, "activity_title": str(row["activity_title"]), "declared_hours": int(row["declared_hours"]), "reference_semester": str(row["reference_semester"]), "docente_status": str(row["docente_status"]), "institutional_status": str(row["institutional_status"]), "submitted_at": _utc(row["submitted_at"]), "decided_at": _utc(row["decided_at"]) if row.get("decided_at") else None, "_academic_calculation_snapshot": row.get("academic_calculation_snapshot"), "_homologated_hours": int(row.get("homologated_hours") or 0), "_academic_rule_version_id": row.get("academic_rule_version_id"), "_academic_rule_checksum": row.get("academic_rule_checksum")}
        if include_rejection:
            item["rejection"] = {"justification": row.get("decision_justification"), "author": {"user_id": str(row["decision_author_user_id"]), "name": str(row["decision_author_name"])} if row.get("decision_author_user_id") else None, "decided_at": _utc(row["decided_at"]) if row.get("decided_at") else None, "metadata_status": "COMPLETE" if row.get("decision_justification") and row.get("decision_author_user_id") and row.get("decided_at") else "LEGACY_INCOMPLETE"}
        return item

    @staticmethod
    def _hours_item(item: dict[str, Any]) -> dict[str, Any]:
        snapshot = item.get("_academic_calculation_snapshot")
        calculated = snapshot.get("calculated_hours") if isinstance(snapshot, dict) and isinstance(snapshot.get("calculated_hours"), int) else None
        return {"certificate_id": item["certificate_id"], "revision_id": item["current_revision_id"], "category": item["category"], "declared_hours": item["declared_hours"], "calculated_hours": calculated, "approved_hours": int(item["_homologated_hours"] if item["docente_status"] in {"VALIDADO", "VALIDADO_PARCIAL"} else 0), "docente_status": item["docente_status"], "institutional_status": item["institutional_status"], "rule_snapshot": {"version_id": item.get("_academic_rule_version_id"), "checksum": item.get("_academic_rule_checksum")} if item.get("_academic_rule_version_id") and item.get("_academic_rule_checksum") else None, "submitted_at": item["submitted_at"]}
