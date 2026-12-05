from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from backend.app.domain.accounts import UserAccount, UserProfile
from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import Capability
from backend.app.services.academic_reports import (
    AcademicReportsRepository,
    InvalidReportQueryError,
    ReportAuthorizationError,
    ReportResourceNotFoundError,
    normalize_id,
    normalize_semester,
)
from backend.app.services.audit import AuditService, RecordAuditEventCommand


DASHBOARD_TYPES = {"STUDENT", "VALIDATOR", "ADMIN"}
ASYNC_DASHBOARD_TYPES = {"VALIDATOR_DASHBOARD", "ADMIN_DASHBOARD"}
DASHBOARD_FILTERS = ("course_id", "reference_semester", "grade_id", "rule_version_id")
METRIC_ORDER = {
    "STUDENT": (
        "REQUIRED_HOURS",
        "DECLARED_HOURS",
        "CALCULATED_HOURS",
        "APPROVED_HOURS",
        "AWAITING_IDUFF_HOURS",
        "CONFIRMED_HOURS",
        "REFUSED_HOURS",
        "MISSING_HOURS",
        "REQUIREMENT_STATUS",
    ),
    "VALIDATOR": (
        "ACTIVE_CERTIFICATES",
        "PENDING_VALIDATION",
        "AWAITING_IDUFF",
        "REJECTED_CERTIFICATES",
        "BELOW_EXPECTED_STUDENTS",
        "APPROVED_HOURS",
    ),
    "ADMIN": (
        "ACTIVE_CERTIFICATES",
        "PENDING_VALIDATION",
        "AWAITING_IDUFF",
        "REJECTED_CERTIFICATES",
        "BELOW_EXPECTED_STUDENTS",
        "APPROVED_HOURS",
    ),
}


class DashboardError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str,
        status: int,
        field_errors: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.field_errors = field_errors or []


def utc_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def normalize_dashboard_filters(
    filters: dict[str, Any], *, dashboard_type: str
) -> dict[str, str | None]:
    if dashboard_type not in DASHBOARD_TYPES:
        raise DashboardError("Tipo de dashboard inválido.", code="INVALID_QUERY", status=422)
    allowed = {"reference_semester"} if dashboard_type == "STUDENT" else set(DASHBOARD_FILTERS)
    unknown = set(filters) - allowed
    if unknown:
        errors = [{"field": field, "code": "UNSUPPORTED"} for field in sorted(unknown)]
        raise DashboardError(
            "Filtro não permitido para o perfil.",
            code="INVALID_QUERY",
            status=422,
            field_errors=errors,
        )
    try:
        normalized: dict[str, str | None] = {}
        for field in DASHBOARD_FILTERS:
            value = filters.get(field)
            normalized[field] = (
                normalize_semester(value)
                if field == "reference_semester"
                else normalize_id(value, field)
            )
        if dashboard_type == "STUDENT":
            normalized = {"reference_semester": normalized["reference_semester"]}
        return normalized
    except InvalidReportQueryError as exc:
        raise DashboardError(
            str(exc), code=exc.code, status=422, field_errors=exc.field_errors
        ) from exc


class AcademicDashboardService:
    def __init__(
        self,
        dsn: str,
        reports: AcademicReportsRepository,
        audit_service: AuditService | None = None,
    ) -> None:
        self._dsn = dsn
        self._reports = reports
        self._audit_service = audit_service

    def resolve_scope(
        self,
        actor: UserAccount,
        *,
        dashboard_type: str,
        filters: dict[str, Any],
    ) -> tuple[dict[str, str | None], tuple[str, ...]]:
        normalized = normalize_dashboard_filters(filters, dashboard_type=dashboard_type)
        expected_profile = {
            "STUDENT": UserProfile.ALUNO,
            "VALIDATOR": UserProfile.VALIDADOR,
            "ADMIN": UserProfile.ADMINISTRADOR,
        }[dashboard_type]
        if actor.profile is not expected_profile:
            self._audit_denied(actor, dashboard_type, "PROFILE_MISMATCH")
            raise DashboardError(
                "Dashboard indisponível para este perfil.",
                code="CAPABILITY_REQUIRED",
                status=403,
            )
        try:
            scope = self._reports.authorize(
                actor,
                Capability.VIEW_DASHBOARDS,
                course_id=(
                    None
                    if dashboard_type == "STUDENT"
                    else normalized.get("course_id")
                ),
                ownership_user_id=actor.user_id if dashboard_type == "STUDENT" else None,
            )
        except ReportAuthorizationError as exc:
            self._audit_denied(actor, dashboard_type, "CAPABILITY_OR_SCOPE")
            status = 404 if normalized.get("course_id") else 403
            code = "RESOURCE_NOT_FOUND" if status == 404 else "CAPABILITY_REQUIRED"
            raise DashboardError("Recurso não encontrado." if status == 404 else str(exc), code=code, status=status) from exc
        except ReportResourceNotFoundError as exc:
            raise DashboardError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404) from exc
        scope = tuple(sorted(scope))
        if dashboard_type == "STUDENT":
            profile = self._student_profile(actor.user_id)
            if profile is not None:
                course_id = str(profile["course_id"])
                if course_id not in scope:
                    self._audit_denied(actor, dashboard_type, "PROFILE_SCOPE")
                    raise DashboardError(
                        "Recurso não encontrado.",
                        code="RESOURCE_NOT_FOUND",
                        status=404,
                    )
                normalized["course_id"] = course_id
                normalized["grade_id"] = str(profile["grade_id"])
                scope = (course_id,)
        try:
            self._validate_relations(scope, normalized)
        except DashboardError:
            self._audit_denied(actor, dashboard_type, "FILTER_RELATION")
            raise
        return normalized, scope

    def requires_async(self, dashboard_type: str, scope: tuple[str, ...]) -> bool:
        return dashboard_type in {"VALIDATOR", "ADMIN"} and len(scope) > 1

    def build(
        self,
        actor: UserAccount,
        *,
        dashboard_type: str,
        filters: dict[str, Any],
        course_ids: tuple[str, ...] | None = None,
        reference_at: datetime | None = None,
    ) -> dict[str, Any]:
        normalized, resolved = self.resolve_scope(
            actor, dashboard_type=dashboard_type, filters=filters
        )
        if course_ids is not None:
            requested_scope = tuple(sorted(course_ids))
            if not set(requested_scope).issubset(resolved):
                raise DashboardError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404)
            resolved = requested_scope
        reference_at = (reference_at or datetime.now(UTC)).astimezone(UTC)
        if dashboard_type == "STUDENT":
            envelope = self._student(actor, normalized, resolved, reference_at)
        else:
            envelope = self._aggregate(actor, dashboard_type, normalized, resolved, reference_at)
        self._audit(actor, dashboard_type, resolved, reference_at, envelope["correlation_id"])
        return envelope

    def _student(
        self,
        actor: UserAccount,
        filters: dict[str, str | None],
        scope: tuple[str, ...],
        reference_at: datetime,
    ) -> dict[str, Any]:
        limitations: list[dict[str, str]] = []
        breakdowns: list[dict[str, Any]] = []
        required: int | None = None
        declared: int | None = None
        calculated: int | None = None
        approved: int | None = None
        awaiting: int | None = None
        confirmed: int | None = None
        refused: int | None = None
        missing: int | None = None
        requirement_status: str | None = None
        calculation_status = "INCONCLUSIVE"
        target_status = "INCONCLUSIVE"

        if scope:
            report = self._reports.hours(
                actor,
                student_id=actor.user_id,
                course_id=scope[0],
                filters={
                    "reference_semester": filters.get("reference_semester"),
                    "category_id": None,
                },
                course_ids=scope,
                page_size=100,
                cursor=None,
                report_type="STUDENT_DASHBOARD",
                reference_at=reference_at,
            )
            summary = report["summary"]
            declared = int(summary["declared_hours"])
            calculated_value = summary["calculated_hours"]
            calculated = int(calculated_value) if calculated_value is not None else None
            approved = int(summary["approved_hours"])
            refused = int(summary["refused_hours"])
            awaiting = int(summary["institutional"]["awaiting_iduff_hours"])
            confirmed = int(summary["institutional"]["confirmed_hours"])
            calculation_status = str(summary["calculation_status"])
            limitations.extend(summary["limitations"])

            target_page = self._reports.low_workload_students(
                actor,
                filters={
                    "course_id": scope[0],
                    "grade_id": filters.get("grade_id"),
                    "rule_version_id": None,
                    "q": None,
                    "_student_id": actor.user_id,
                    "_include_meets": True,
                },
                course_ids=scope,
                page_size=1,
                cursor=None,
                reference_at=reference_at,
            )
            if target_page.items:
                target = target_page.items[0]
                limitations.extend(target["limitations"])
                minimum = target["criterion"]["minimum_required_hours"]
                if target["target_rule"] is not None and minimum is not None:
                    required = int(minimum)
                    missing = max(required - approved, 0)
                    requirement_status = "SATISFIED" if missing == 0 else "PENDING"
                    target_status = "COMPLETE"
            if target_status == "INCONCLUSIVE":
                limitations.append(
                    {
                        "code": "TARGET_RULE_INCONCLUSIVE",
                        "message": "A regra-alvo aplicável está ausente ou ambígua para o instante de referência.",
                    }
                )

            category_cursor: str | None = None
            while True:
                category_page = self._reports.hours_by_category(
                    actor,
                    filters={
                        "course_id": scope[0],
                        "grade_id": filters.get("grade_id"),
                        "rule_version_id": None,
                        "category_id": None,
                        "subcategory_id": None,
                        "_student_id": actor.user_id,
                        "_reference_semester": filters.get("reference_semester"),
                    },
                    course_ids=scope,
                    page_size=100,
                    cursor=category_cursor,
                    reference_at=reference_at,
                )
                breakdowns.extend(category_page.items)
                if not category_page.has_more:
                    break
                category_cursor = category_page.next_cursor
        else:
            limitations.append(
                {
                    "code": "ACADEMIC_PROFILE_UNAVAILABLE",
                    "message": "Não há perfil acadêmico autorizado para estabelecer o recorte.",
                }
            )

        drill_down = {
            "kind": "STUDENT_CERTIFICATE_HISTORY",
            "href": "/aluno#student-certificate-history",
        }
        scoped_state = "COMPLETE" if scope else "INCONCLUSIVE"
        metrics = [
            self._metric("REQUIRED_HOURS", "Carga exigida", "HOURS", required, target_status, "ACTIVE_TARGET_RULE", drill_down),
            self._metric("DECLARED_HOURS", "Carga declarada", "HOURS", declared, scoped_state, "OV2_05_STUDENT_HOURS", drill_down),
            self._metric("CALCULATED_HOURS", "Carga calculada", "HOURS", calculated, calculation_status, "OV2_05_RULE_SNAPSHOT", drill_down),
            self._metric("APPROVED_HOURS", "Carga aprovada", "HOURS", approved, scoped_state, "OV2_05_DOCENTE_DECISION", drill_down),
            self._metric("AWAITING_IDUFF_HOURS", "Carga aguardando confirmação IdUFF", "HOURS", awaiting, scoped_state, "OV2_04_INSTITUTIONAL_AXIS", drill_down),
            self._metric("CONFIRMED_HOURS", "Carga confirmada", "HOURS", confirmed, scoped_state, "OV2_04_INSTITUTIONAL_AXIS", drill_down),
            self._metric("REFUSED_HOURS", "Carga recusada", "HOURS", refused, scoped_state, "OV2_04_DOCENTE_REJECTED", drill_down),
            self._metric("MISSING_HOURS", "Carga faltante", "HOURS", missing, target_status, "ACTIVE_TARGET_RULE_MINUS_APPROVED", drill_down),
            self._metric("REQUIREMENT_STATUS", "Situação do requisito", "STATUS", requirement_status, target_status, "ACTIVE_TARGET_RULE", drill_down),
        ]
        breakdowns.sort(key=self._breakdown_key)
        return self._envelope(
            "STUDENT", filters, scope, reference_at, metrics, breakdowns, limitations
        )

    def _aggregate(
        self,
        actor: UserAccount,
        dashboard_type: str,
        filters: dict[str, str | None],
        scope: tuple[str, ...],
        reference_at: datetime,
    ) -> dict[str, Any]:
        counts, count_states, count_limitations = self._certificate_counts(
            actor, scope, filters, reference_at
        )
        below_expected = 0
        low_inconclusive = False
        approved_hours = 0
        breakdowns: list[dict[str, Any]] = []
        limitations: list[dict[str, str]] = list(count_limitations)
        for course_id in scope:
            common = {
                "course_id": course_id,
                "grade_id": filters.get("grade_id"),
                "rule_version_id": filters.get("rule_version_id"),
            }
            cursor = None
            while True:
                page = self._reports.low_workload_students(
                    actor,
                    filters={**common, "q": None},
                    course_ids=(course_id,),
                    page_size=100,
                    cursor=cursor,
                    reference_at=reference_at,
                )
                below_expected += sum(item["classification"] == "BELOW_EXPECTED" for item in page.items)
                low_inconclusive = low_inconclusive or any(item["classification"] == "INCONCLUSIVE" for item in page.items)
                if not page.has_more:
                    break
                cursor = page.next_cursor
            cursor = None
            while True:
                page = self._reports.hours_by_category(
                    actor,
                    filters={**common, "category_id": None, "subcategory_id": None},
                    course_ids=(course_id,),
                    page_size=100,
                    cursor=cursor,
                    reference_at=reference_at,
                )
                breakdowns.extend(page.items)
                approved_hours += sum(
                    int(item["totals"]["approved_hours"]) for item in page.items
                )
                if not page.has_more:
                    break
                cursor = page.next_cursor
        if low_inconclusive:
            limitations.append({"code": "LOW_WORKLOAD_INCONCLUSIVE", "message": "Há estudantes sem regra/snapshot autoritativo para classificar a carga."})
        breakdowns.sort(key=self._breakdown_key)
        metrics = [
            self._metric("ACTIVE_CERTIFICATES", "Certificados ativos", "CERTIFICATES", counts["active"], count_states["active"], "OV2_04_CERTIFICATE_REPORT_ITEM"),
            self._metric("PENDING_VALIDATION", "Pendentes de validação", "CERTIFICATES", counts["pending"], count_states["pending"], "OV2_04_PENDING_VALIDATION"),
            self._metric("AWAITING_IDUFF", "Aguardando confirmação IdUFF", "CERTIFICATES", counts["awaiting"], count_states["awaiting"], "OV2_04_AWAITING_IDUFF"),
            self._metric("REJECTED_CERTIFICATES", "Certificados recusados", "CERTIFICATES", counts["rejected"], count_states["rejected"], "OV2_04_REJECTED_CERTIFICATES"),
            self._metric("BELOW_EXPECTED_STUDENTS", "Estudantes abaixo da carga esperada", "STUDENTS", below_expected, "INCONCLUSIVE" if low_inconclusive else "COMPLETE", "OV2_05_LOW_WORKLOAD"),
            self._metric("APPROVED_HOURS", "Horas aprovadas", "HOURS", approved_hours, "COMPLETE", "OV2_05_HOURS_BY_CATEGORY"),
        ]
        if (
            len(scope) == 1
            and Capability.VIEW_OPERATIONAL_REPORTS
            in self._reports.capabilities(actor.user_id)
        ):
            common_query = {
                key: value
                for key, value in filters.items()
                if value is not None and key in {"course_id", "reference_semester", "grade_id", "rule_version_id"}
            }
            common_query["course_id"] = scope[0]
            detail_reports = {
                "PENDING_VALIDATION": "pending-validation",
                "AWAITING_IDUFF": "awaiting-iduff",
                "REJECTED_CERTIFICATES": "rejected-certificates",
                "BELOW_EXPECTED_STUDENTS": "low-workload-students",
                "APPROVED_HOURS": "hours-by-category",
            }
            ui_path = "/validador" if dashboard_type == "VALIDATOR" else "/admin"
            for metric in metrics:
                report_name = detail_reports.get(metric["key"])
                if report_name:
                    query = {"report": report_name, **common_query}
                    metric["drill_down"] = {
                        "kind": "OPERATIONAL_REPORT",
                        "href": f"{ui_path}?{urlencode(query)}#academic-operational-reports-title",
                    }
        return self._envelope(dashboard_type, filters, scope, reference_at, metrics, breakdowns, limitations)

    def _certificate_counts(
        self,
        actor: UserAccount,
        scope: tuple[str, ...],
        filters: dict[str, str | None],
        reference_at: datetime,
    ) -> tuple[dict[str, int], dict[str, str], list[dict[str, str]]]:
        counts = {"active": 0, "pending": 0, "awaiting": 0, "rejected": 0}
        states = {key: "COMPLETE" for key in counts}
        limitations: list[dict[str, str]] = []
        if not scope:
            return counts, states, limitations

        report_filters = {
            "reference_semester": filters.get("reference_semester"),
            "grade_id": filters.get("grade_id"),
            "course_id": filters.get("course_id"),
            "_rule_version_id": filters.get("rule_version_id"),
        }
        current_items = self._certificate_items(
            actor,
            report_type="DASHBOARD_ACTIVE_CERTIFICATES",
            filters=report_filters,
            scope=scope,
            reference_at=reference_at,
        )
        known_docente = {
            "SUBMETIDO",
            "EM_ANALISE",
            "DEVOLVIDO_PARA_CORRECAO",
            "VALIDADO",
            "VALIDADO_PARCIAL",
            "RECUSADO",
            "DUPLICADO",
            "REDUNDANTE",
            "ARQUIVADO",
        }
        inactive_docente = {"DUPLICADO", "REDUNDANTE", "ARQUIVADO"}
        known_institutional = {
            "SEM_ENCAMINHAMENTO_INSTITUCIONAL",
            "ENCAMINHADO_PARA_TRAMITACAO",
            "AGUARDANDO_CONFIRMACAO_IDUFF",
            "CONFIRMADO_ACADEMICAMENTE",
        }
        unknown_docente = False
        unknown_institutional = False
        for item in current_items:
            docente_status = str(item["docente_status"])
            institutional_status = str(item["institutional_status"])
            if docente_status not in known_docente:
                unknown_docente = True
            elif docente_status not in inactive_docente:
                counts["active"] += 1
            if docente_status == "SUBMETIDO":
                counts["pending"] += 1
            if institutional_status not in known_institutional:
                unknown_institutional = True
            elif institutional_status == "AGUARDANDO_CONFIRMACAO_IDUFF":
                counts["awaiting"] += 1

        rejected_items = self._certificate_items(
            actor,
            report_type="REJECTED_CERTIFICATES",
            filters=report_filters,
            scope=scope,
            reference_at=reference_at,
            rejected=True,
        )
        counts["rejected"] = len(rejected_items)
        if unknown_docente:
            states["active"] = "INCONCLUSIVE"
            states["pending"] = "INCONCLUSIVE"
            states["rejected"] = "INCONCLUSIVE"
            limitations.append(
                {
                    "code": "UNKNOWN_DOCENTE_STATUS",
                    "message": "Há certificado com estado docente sem classificação explícita na fonte.",
                }
            )
        if unknown_institutional:
            states["awaiting"] = "INCONCLUSIVE"
            limitations.append(
                {
                    "code": "UNKNOWN_INSTITUTIONAL_STATUS",
                    "message": "Há certificado com estado institucional sem classificação explícita na fonte.",
                }
            )
        return counts, states, limitations

    def _certificate_items(
        self,
        actor: UserAccount,
        *,
        report_type: str,
        filters: dict[str, Any],
        scope: tuple[str, ...],
        reference_at: datetime,
        rejected: bool = False,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            page = self._reports.list_report(
                actor,
                report_type,
                filters,
                scope,
                100,
                cursor,
                [
                    "decided_at:desc" if rejected else "submitted_at:asc",
                    "certificate_id:desc" if rejected else "certificate_id:asc",
                ],
                rejected=rejected,
                reference_at=reference_at,
            )
            items.extend(page.items)
            if not page.has_more:
                return items
            cursor = page.next_cursor

    def _validate_relations(self, scope: tuple[str, ...], filters: dict[str, str | None]) -> None:
        grade_id, rule_id = filters.get("grade_id"), filters.get("rule_version_id")
        if not grade_id and not rule_id:
            return
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            if grade_id:
                row = connection.execute(
                    "SELECT course_id FROM sgi_curriculum_grades WHERE grade_id=%s AND active=TRUE",
                    (grade_id,),
                ).fetchone()
                if row is None or str(row["course_id"]) not in scope:
                    raise DashboardError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404)
            if rule_id:
                row = connection.execute(
                    "SELECT course_id,grade_id FROM sgi_academic_rule_versions WHERE rule_version_id=%s",
                    (rule_id,),
                ).fetchone()
                if row is None or str(row["course_id"]) not in scope or (grade_id and str(row["grade_id"]) != grade_id):
                    raise DashboardError("Recurso não encontrado.", code="RESOURCE_NOT_FOUND", status=404)

    def _student_profile(self, user_id: str) -> dict[str, Any] | None:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = connection.execute(
                "SELECT course_id,grade_id FROM sgi_academic_profiles WHERE user_id=%s",
                (user_id,),
            ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _metric(
        key: str,
        label: str,
        unit: str,
        value: Any,
        state: str = "COMPLETE",
        source: str = "OV2_APPROVED_ORACLE",
        drill_down: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return {
            "key": key,
            "label": label,
            "unit": unit,
            "value": value if state == "COMPLETE" else None,
            "state": state,
            "source": source,
            "drill_down": drill_down,
        }

    def _envelope(self, dashboard_type: str, filters: dict[str, Any], scope: tuple[str, ...], reference_at: datetime, metrics: list[dict[str, Any]], breakdowns: list[dict[str, Any]], limitations: list[dict[str, str]]) -> dict[str, Any]:
        versions = self._rule_context(scope, filters, reference_at)
        if not versions:
            limitations = [
                *limitations,
                {
                    "code": "RULE_CONTEXT_UNAVAILABLE",
                    "message": "Não há versão de regra ativa ou submissão contribuinte para este recorte; os indicadores dependentes de regra permanecem inconclusivos.",
                },
            ]
        catalog_position = {
            key: position for position, key in enumerate(METRIC_ORDER[dashboard_type])
        }
        ordered_metrics = sorted(
            metrics,
            key=lambda item: (
                catalog_position.get(item["key"], len(catalog_position)), item["key"]
            ),
        )
        unique_limitations: list[dict[str, str]] = []
        seen_limitations: set[tuple[str, str]] = set()
        for limitation in limitations:
            identity = (limitation["code"], limitation["message"])
            if identity not in seen_limitations:
                seen_limitations.add(identity)
                unique_limitations.append(limitation)
        reference_text = utc_text(reference_at)
        return {
            "dashboard_type": dashboard_type,
            "reference_at": reference_text,
            "query_definition": {"filters": filters, "scope_type": "SINGLE_COURSE" if len(scope) == 1 else "MULTI_COURSE", "course_ids": list(scope), "reference_at": reference_text},
            "rule_context": {"versions": versions, "status": "COMPLETE" if versions else "INCONCLUSIVE"},
            "metrics": ordered_metrics,
            "breakdowns": breakdowns,
            "limitations": unique_limitations,
            "generated_at": utc_text(datetime.now(UTC)),
            "correlation_id": str(uuid4()),
        }

    def _rule_context(self, scope: tuple[str, ...], filters: dict[str, Any], reference_at: datetime) -> list[dict[str, str]]:
        if not scope:
            return []
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            rows = connection.execute(
                """SELECT DISTINCT version_id,checksum,context_kind
                     FROM (
                         SELECT submitted.academic_rule_version_id AS version_id,
                                submitted.academic_rule_checksum AS checksum,
                                'CONTRIBUTION'::text AS context_kind
                           FROM sgi_submitted_certificates submitted
                           JOIN sgi_certificate_revisions revision
                             ON revision.revision_id=submitted.current_revision_id
                          WHERE submitted.course_id=ANY(%(course_ids)s)
                            AND submitted.submitted_at<=%(reference_at)s
                            AND submitted.academic_rule_version_id IS NOT NULL
                            AND submitted.academic_rule_checksum IS NOT NULL
                            AND (%(grade_id)s::text IS NULL OR submitted.grade_id=%(grade_id)s)
                            AND (%(reference_semester)s::text IS NULL OR revision.reference_semester=%(reference_semester)s)
                            AND (%(rule_version_id)s::text IS NULL OR submitted.academic_rule_version_id=%(rule_version_id)s)
                         UNION ALL
                         SELECT rule_version_id,checksum,'TARGET'::text
                           FROM sgi_academic_rule_versions
                          WHERE course_id=ANY(%(course_ids)s)
                            AND status='ACTIVE'
                            AND effective_from<=%(reference_at)s
                            AND (effective_to IS NULL OR effective_to>%(reference_at)s)
                            AND (%(grade_id)s::text IS NULL OR grade_id=%(grade_id)s)
                            AND (%(rule_version_id)s::text IS NULL OR rule_version_id=%(rule_version_id)s)
                     ) considered
                    ORDER BY version_id,checksum,context_kind""",
                {
                    "course_ids": list(scope),
                    "reference_at": reference_at,
                    "grade_id": filters.get("grade_id"),
                    "reference_semester": filters.get("reference_semester"),
                    "rule_version_id": filters.get("rule_version_id"),
                },
            ).fetchall()
        return [
            {
                "version_id": str(row["version_id"]),
                "checksum": str(row["checksum"]),
                "context_kind": str(row["context_kind"]),
            }
            for row in rows
        ]

    @staticmethod
    def _breakdown_key(item: dict[str, Any]) -> tuple[str, str, str, str, str]:
        key = item.get("group_key", item)
        return tuple(str(key.get(field) or "\uffff") for field in ("course_id", "grade_id", "rule_version_id", "category_id", "subcategory_id"))

    def _audit_denied(
        self, actor: UserAccount, dashboard_type: str, reason: str
    ) -> None:
        if self._audit_service is None:
            return
        try:
            self._audit_service.record_event(
                RecordAuditEventCommand(
                    actor=AuditActor.user(actor.user_id),
                    action_type="DASHBOARD_ACCESS_DENIED",
                    detail=(
                        f"entity=dashboard;dashboard_type={dashboard_type};"
                        f"reason={reason};result=DENIED"
                    ),
                )
            )
        except Exception:
            pass

    def _audit(self, actor: UserAccount, dashboard_type: str, scope: tuple[str, ...], reference_at: datetime, correlation_id: str) -> None:
        if self._audit_service is None:
            return
        try:
            self._audit_service.record_event(
                RecordAuditEventCommand(
                    actor=AuditActor.user(actor.user_id),
                    action_type="DASHBOARD_VIEWED",
                    detail=(f"entity=dashboard;dashboard_type={dashboard_type};reference_at={utc_text(reference_at)};"
                            f"scope_count={len(scope)};correlation_id={correlation_id};result=ALLOWED"),
                )
            )
        except Exception:
            pass
