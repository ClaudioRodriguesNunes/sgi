from __future__ import annotations

from datetime import UTC, datetime
from dataclasses import replace
import hashlib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.app.api.academic import (
    OV203ComparisonResponse,
    get_ov2_03_comparison_service,
    get_validator_course_scope_service,
)
from backend.app.api.auth import (
    get_identity_confirmation_service,
    get_session_service,
    get_user_account_repository,
)
from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.authorization import Capability
from backend.app.domain.ov2_03 import (
    ComparisonFile,
    ComparisonStatus,
    CurricularEvaluationInput,
    HistoryItem,
    compare_file_collections,
    evaluate_curricular_recommendation,
)
from backend.app.main import create_app
from backend.app.services.audit import AuditService
from backend.app.services.evidence_storage import EvidenceContent, EvidenceIntegrity, EvidenceStorageError
from backend.app.services.identity_confirmation import (
    IdentityConfirmationService,
    InMemoryIdentityConfirmationSender,
)
from backend.app.services.ov2_03 import ComparisonReadResult, OV203ComparisonService
from backend.app.services.sessions import SignedSessionService
from backend.app.services.validator_scope import ValidatorCourseScopeService


def _file(
    file_id: str,
    position: int,
    content: bytes | None,
    *,
    title: str = "Atividade",
    persisted: bool = True,
) -> ComparisonFile:
    digest = hashlib.sha256(content).hexdigest() if content is not None else None
    return ComparisonFile(
        file_id=file_id,
        position=position,
        name=f"{file_id}.pdf",
        mime_type="application/pdf; charset=binary",
        extension=".PDF",
        size_bytes=len(content) if content is not None else 10,
        content=content,
        metadata={
            "title": title,
            "responsible_institution": "Instituto",
            "realization_month_year": "2026-01",
            "declared_hours": 10,
            "reference_semester": "2026.1",
            "category": "cat",
            "subtype": None,
            "proof_type": "Certificado",
            "project_name": None,
            "project_condition": "SEM_PROJETO",
            "scholarship_condition": "SEM_BOLSA",
        },
        persisted_hash_algorithm="sha256-v1" if persisted else None,
        persisted_hash_value=digest if persisted else None,
        persisted_hash_size_bytes=len(content) if content is not None and persisted else None,
    )


def _curricular_snapshot() -> dict[str, object]:
    return {
        "ov2_03": {
            "curricular_entity_id": "entity",
            "category": "category",
            "subtype": "subtype",
            "semester_or_period": "2026.1",
            "declared_hours": 10,
            "history_items": [],
            "previously_credited_hours": 0,
            "rule_version": "1",
            "history_snapshot_id": "fixture:OV2-03:history",
            "reduction_claims": [],
            "rule": {
                "rule_id": "rule",
                "version": "1",
                "checksum": "a" * 64,
                "origin": "SYNTHETIC",
                "validity": "2026.1-2026.2",
                "limits": [{"scope_kind": "ENTITY", "scope_value": "entity", "max_hours": 10, "cumulative": False}],
                "allowed_reduction_causes": [],
            },
        }
    }


def _revision_fixture(certificate_id: str, revision_id: str, file_id: str) -> SimpleNamespace:
    file_item = SimpleNamespace(
        file_id=file_id,
        position=1,
        original_filename=f"{file_id}.pdf",
        mime_type="application/pdf",
        extension="pdf",
        size_bytes=4,
    )
    return SimpleNamespace(
        revision_id=revision_id,
        certificate_id=certificate_id,
        files=(file_item,),
        activity_title="Atividade",
        responsible_institution="Instituto",
        realization_year=2026,
        realization_month=1,
        declared_hours=10,
        reference_semester="2026.1",
        category_id="category",
        subtype="subtype",
        proof_type="Certificado",
        project_condition=SimpleNamespace(value="SEM_PROJETO"),
        project_name=None,
        scholarship_condition=SimpleNamespace(value="SEM_BOLSA"),
        academic_calculation_snapshot=_curricular_snapshot(),
    )


class _ComparisonFixtureRepository:
    def __init__(
        self,
        *,
        base_grade: str = "curriculum",
        target_grade: str = "curriculum",
        missing_revision: bool = False,
        foreign_file: bool = False,
    ) -> None:
        self.base_grade = base_grade
        self.target_grade = target_grade
        self.missing_revision = missing_revision
        self.foreign_file = foreign_file
        self.foreign_collection = {"foreign-file": "other-revision"} if foreign_file else {}
        self.calls: list[tuple[str, object]] = []

    def get_validator_certificate_detail_by_course_ids(self, certificate_id, course_ids):
        self.calls.append(("detail", certificate_id))
        return SimpleNamespace(
            user_id="student",
            course_id="course",
            grade_id=self.base_grade if certificate_id == "base-cert" else self.target_grade,
        )

    def list_certificate_revisions_by_course_ids(self, certificate_id, course_ids):
        self.calls.append(("revisions", certificate_id))
        if self.missing_revision and certificate_id == "base-cert":
            return []
        revision_id = "base-revision" if certificate_id == "base-cert" else "target-revision"
        return [_revision_fixture(certificate_id, revision_id, "foreign-file" if self.foreign_file else revision_id + "-file")]

    def get_certificate_revision_file_by_course_ids(self, certificate_id, revision_id, course_ids, file_id=None):
        self.calls.append(("file", certificate_id, revision_id, file_id))
        if self.foreign_file:
            return None
        content = b"base" if certificate_id == "base-cert" else b"targ"
        return SimpleNamespace(
            original_filename=f"{file_id}.pdf",
            mime_type="application/pdf",
            extension="pdf",
            size_bytes=len(content),
            content_hash_algorithm="sha256-v1",
            content_hash=hashlib.sha256(content).hexdigest(),
            storage_reference=f"safe-{file_id}",
        )


class _ComparisonFixtureStorage:
    def __init__(self, unavailable_references: set[str] | None = None) -> None:
        self.unavailable_references = unavailable_references or set()
        self.reads: list[str] = []

    def read(self, storage_reference, *, expected_integrity):
        self.reads.append(storage_reference)
        if storage_reference in self.unavailable_references:
            raise EvidenceStorageError("fixture unavailable")
        content = b"base" if storage_reference.endswith("base-revision-file") else b"targ"
        return EvidenceContent(
            content=content,
            integrity=EvidenceIntegrity(algorithm="sha256-v1", digest=hashlib.sha256(content).hexdigest()),
        )


class _AuditCursor:
    def __init__(self, connection) -> None:
        self._connection = connection

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, query, params=None):
        self._connection.executed.append((query, params))
        if self._connection.execute_error is not None:
            raise self._connection.execute_error


class _AuditConnection:
    def __init__(self, *, execute_error=None) -> None:
        self.committed = False
        self.rolled_back = False
        self.cursor_calls = 0
        self.executed = []
        self.execute_error = execute_error
        self.committed_events = []
        self._pending_events = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_type is not None:
            self.rollback()
        return False

    def cursor(self):
        self.cursor_calls += 1
        return _AuditCursor(self)

    def stage_event(self, event, sink) -> None:
        self._pending_events.append((event, sink))

    def commit(self):
        self.committed_events.extend(event for event, _sink in self._pending_events)
        for event, sink in self._pending_events:
            sink.append(event)
        self._pending_events.clear()
        self.committed = True

    def rollback(self):
        self._pending_events.clear()
        self.rolled_back = True


class _AuditWriter:
    def __init__(self) -> None:
        self.events = []

    def append_event_in_transaction(self, event, connection):
        stage_event = getattr(connection, "stage_event", None)
        if stage_event is None:
            self.events.append(event)
        else:
            stage_event(event, self.events)
        return event


def _fixture_comparison_service(repository, storage, audit_writer=None) -> OV203ComparisonService:
    audit_writer = audit_writer or _AuditWriter()
    audit_service = AuditService(
        repository=object(),
        clock=lambda: datetime(2026, 10, 6, tzinfo=UTC),
        event_id_factory=iter(("event-1", "event-2")).__next__,
    )
    return OV203ComparisonService(
        repository=repository,
        evidence_storage=storage,
        audit_service=audit_service,
        audit_writer=audit_writer,
        database_dsn="postgresql://unused",
    )


class ComparisonTests(unittest.TestCase):
    def test_hash_equal_is_exposed_as_equivalent(self) -> None:
        result = compare_file_collections([_file("base", 1, b"same")], [_file("target", 1, b"same")])
        self.assertEqual(result.status, ComparisonStatus.HASH_IDENTICO_PRESENTE)
        self.assertEqual(result.pairs[0]["hash_signal"], "HASH_EQUIVALENTE")

    def test_hash_different_is_not_duplicate(self) -> None:
        result = compare_file_collections([_file("base", 1, b"base")], [_file("target", 1, b"target")])
        self.assertEqual(result.status, ComparisonStatus.HASH_IDENTICO_AUSENTE)
        self.assertEqual(result.pairs[0]["hash_signal"], "HASH_DIFERENTE")

    def test_unknown_hash_algorithm_is_inconclusive_even_when_content_is_available(self) -> None:
        base = _file("base", 1, b"same")
        unknown_hash = replace(
            base,
            persisted_hash_algorithm="md5",
            persisted_hash_value=hashlib.md5(base.content).hexdigest(),
            persisted_hash_size_bytes=base.size_bytes,
        )
        result = compare_file_collections([unknown_hash], [_file("target", 1, b"same")])
        self.assertEqual(result.status, ComparisonStatus.COMPARACAO_INCONCLUSIVA)
        self.assertEqual(result.pairs[0]["hash_signal"], "INCONCLUSIVO")
        self.assertEqual(result.pairs[0]["base_file"]["hash"]["algorithm"], "md5")
        self.assertIsNone(result.pairs[0]["base_file"]["hash"]["value"])

    def test_two_by_three_is_full_cartesian_product(self) -> None:
        result = compare_file_collections(
            [_file("b1", 1, b"one"), _file("b2", 2, b"two")],
            [_file("t1", 1, b"different"), _file("t2", 2, b"two"), _file("t3", 3, b"other")],
        )
        self.assertEqual(result.counts["pair_count"], 6)
        self.assertEqual(result.status, ComparisonStatus.HASH_IDENTICO_PRESENTE)
        self.assertEqual(
            [(pair["base_file"]["file_id"], pair["target_file"]["file_id"]) for pair in result.pairs],
            [("b1", "t1"), ("b1", "t2"), ("b1", "t3"), ("b2", "t1"), ("b2", "t2"), ("b2", "t3")],
        )

    def test_two_by_two_all_distinct_is_conclusive_without_equivalence(self) -> None:
        result = compare_file_collections(
            [_file("b1", 1, b"one"), _file("b2", 2, b"two")],
            [_file("t1", 1, b"three"), _file("t2", 2, b"four")],
        )
        self.assertEqual(result.status, ComparisonStatus.HASH_IDENTICO_AUSENTE)
        self.assertEqual(result.counts["pair_count"], 4)
        self.assertEqual(result.counts["hash_different_count"], 4)

    def test_inconclusive_pair_blocks_positive_aggregate(self) -> None:
        result = compare_file_collections(
            [_file("base", 1, b"same")],
            [_file("equivalent", 1, b"same"), _file("unavailable", 2, None)],
        )
        self.assertEqual(result.status, ComparisonStatus.COMPARACAO_INCONCLUSIVA)
        self.assertEqual(result.counts["hash_equivalent_count"], 1)
        self.assertEqual(result.counts["hash_inconclusive_count"], 1)

    def test_text_absence_is_explicit_without_erasing_hash_signal(self) -> None:
        base = replace(_file("base", 1, b"same"), text="texto")
        target = replace(_file("target", 1, b"same"), text=None)
        result = compare_file_collections([base], [target])
        self.assertEqual(result.pairs[0]["hash_signal"], "HASH_EQUIVALENTE")
        self.assertEqual(result.pairs[0]["text_signal"], "AUSENTE")

    def test_unavailable_content_never_becomes_hash_different(self) -> None:
        result = compare_file_collections([_file("base", 1, None)], [_file("target", 1, b"target")])
        self.assertEqual(result.status, ComparisonStatus.COMPARACAO_INCONCLUSIVA)
        self.assertEqual(result.pairs[0]["hash_signal"], "INCONCLUSIVO")

    def test_persisted_hash_mismatch_is_inconclusive(self) -> None:
        base = _file("base", 1, b"base")
        base = ComparisonFile(**{**base.__dict__, "persisted_hash_value": "0" * 64}) if hasattr(base, "__dict__") else ComparisonFile(
            file_id=base.file_id,
            position=base.position,
            name=base.name,
            mime_type=base.mime_type,
            extension=base.extension,
            size_bytes=base.size_bytes,
            content=base.content,
            metadata=base.metadata,
            persisted_hash_algorithm=base.persisted_hash_algorithm,
            persisted_hash_value="0" * 64,
            persisted_hash_size_bytes=base.persisted_hash_size_bytes,
        )
        result = compare_file_collections([base], [_file("target", 1, b"target")])
        self.assertEqual(result.status, ComparisonStatus.COMPARACAO_INCONCLUSIVA)
        self.assertEqual(result.pairs[0]["hash_signal"], "INCONCLUSIVO")

    def test_content_size_mismatch_is_inconclusive(self) -> None:
        base = _file("base", 1, b"base")
        base = ComparisonFile(
            file_id=base.file_id,
            position=base.position,
            name=base.name,
            mime_type=base.mime_type,
            extension=base.extension,
            size_bytes=999,
            content=base.content,
            metadata=base.metadata,
            persisted_hash_algorithm=base.persisted_hash_algorithm,
            persisted_hash_value=base.persisted_hash_value,
            persisted_hash_size_bytes=base.persisted_hash_size_bytes,
        )
        result = compare_file_collections([base], [_file("target", 1, b"target")])
        self.assertEqual(result.status, ComparisonStatus.COMPARACAO_INCONCLUSIVA)
        self.assertEqual(result.pairs[0]["hash_signal"], "INCONCLUSIVO")

    def test_invalid_collection_is_inconclusive(self) -> None:
        result = compare_file_collections([_file("base", 1, b"one"), _file("base", 1, b"two")], [_file("target", 1, b"one")])
        self.assertEqual(result.reason_code, "COLECAO_INVALIDA")

    def test_unavailable_file_hash_value_is_redacted(self) -> None:
        result = compare_file_collections([_file("base", 1, None)], [_file("target", 1, b"target")])
        self.assertIsNone(result.pairs[0]["base_file"]["hash"]["value"])
        self.assertEqual(result.pairs[0]["limitations"][0]["code"], "ARQUIVO_INDISPONIVEL")


class CurricularEvaluatorTests(unittest.TestCase):
    def _input(self, previous: int, *, claims: tuple[dict[str, object], ...] = ()) -> CurricularEvaluationInput:
        return CurricularEvaluationInput(
            student_id="student",
            course_id="course",
            curriculum_id="curriculum",
            curricular_entity_id="entity",
            category="category",
            subtype="subtype",
            semester_or_period="2026.1",
            declared_hours=10,
            history_items=(
                HistoryItem(
                    occurrence_id="occurrence-1",
                    student_id="student",
                    course_id="course",
                    curriculum_id="curriculum",
                    curricular_entity_id="entity",
                    category="category",
                    subtype="subtype",
                    semester_or_period="2025.2",
                    academic_status="APROVEITADO_TOTAL",
                    hours=previous,
                    source="fixture",
                    rule_id="rule",
                    rule_version="1",
                ),
            ),
            previously_credited_hours=previous,
            rule={
                "rule_id": "rule",
                "version": "1",
                "checksum": "a" * 64,
                "origin": "SYNTHETIC",
                "validity": "2026.1-2026.2",
                "limits": [
                    {"scope_kind": "ENTITY", "scope_value": "entity", "max_hours": 10, "cumulative": False}
                ],
                "allowed_reduction_causes": [
                    {"code": "DOCUMENTARY_INELIGIBLE", "priority": 1}
                ],
            },
            rule_version="1",
            reduction_claims=claims,
            history_snapshot_id="fixture:OV2-03:history",
        )

    def _history_input(self, *, status: str, hours: int, previous: int | None = None) -> CurricularEvaluationInput:
        data = self._input(hours if previous is None and status.startswith("APROVEITADO_") else (previous or 0))
        item = replace(data.history_items[0], academic_status=status, hours=hours)
        return replace(
            data,
            history_items=(item,),
            previously_credited_hours=(hours if previous is None and status.startswith("APROVEITADO_") else (previous or 0)),
        )

    def test_ten_of_ten_is_total(self) -> None:
        result = evaluate_curricular_recommendation(self._input(0))
        self.assertEqual(result["status"], "TOTAL")
        self.assertEqual(result["hours"]["credited_this_evaluation"], 10)

    def test_ten_of_six_is_partial(self) -> None:
        result = evaluate_curricular_recommendation(self._input(4))
        self.assertEqual(result["status"], "PARCIAL")
        self.assertEqual(result["hours"]["credited_this_evaluation"], 6)
        self.assertEqual(result["hours"]["redundant_hours"], 4)

    def test_ten_of_zero_is_inexistent(self) -> None:
        data = self._input(0)
        data = replace(data, rule={**data.rule, "limits": [{"scope_kind": "ENTITY", "scope_value": "entity", "max_hours": 0, "cumulative": False}]})
        result = evaluate_curricular_recommendation(data)
        self.assertEqual(result["status"], "INEXISTENTE")
        self.assertEqual(result["hours"]["credited_this_evaluation"], 0)
        self.assertEqual(result["hours"]["redundant_hours"], 10)

    def test_approved_history_with_valid_hours_is_conclusive(self) -> None:
        result = evaluate_curricular_recommendation(self._history_input(status="APROVEITADO_TOTAL", hours=4))
        self.assertEqual(result["status"], "PARCIAL")

    def test_non_approved_history_with_zero_hours_is_valid(self) -> None:
        result = evaluate_curricular_recommendation(self._history_input(status="PENDENTE", hours=0))
        self.assertEqual(result["status"], "TOTAL")

    def test_non_approved_history_with_positive_hours_is_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(self._history_input(status="SUBMETIDO", hours=2))
        self.assertEqual(result["status"], "INCONCLUSIVO")
        self.assertIsNone(result["hours"])

    def test_pending_history_with_positive_hours_is_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(self._history_input(status="PENDENTE", hours=2))
        self.assertEqual(result["status"], "INCONCLUSIVO")

    def test_refused_history_with_positive_hours_is_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(self._history_input(status="RECUSADO", hours=2))
        self.assertEqual(result["status"], "INCONCLUSIVO")

    def test_unknown_history_status_is_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(self._history_input(status="DESCONHECIDO", hours=0))
        self.assertEqual(result["status"], "INCONCLUSIVO")

    def test_negative_history_hours_are_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(self._history_input(status="APROVEITADO_TOTAL", hours=-1, previous=0))
        self.assertEqual(result["status"], "INCONCLUSIVO")

    def test_history_hours_must_match_previously_credited_hours(self) -> None:
        result = evaluate_curricular_recommendation(self._history_input(status="APROVEITADO_TOTAL", hours=4, previous=3))
        self.assertEqual(result["status"], "INCONCLUSIVO")

    def test_incomplete_history_context_is_inconclusive(self) -> None:
        data = self._input(0)
        item = replace(data.history_items[0], source="")
        result = evaluate_curricular_recommendation(replace(data, history_items=(item,)))
        self.assertEqual(result["status"], "INCONCLUSIVO")

    def test_incompatible_history_never_produces_academic_recommendation(self) -> None:
        for status, hours in (
            ("PENDENTE", 2),
            ("RECUSADO", 2),
            ("REDUNDANTE", 2),
            ("DUPLICADO", 2),
            ("ARQUIVADO", 2),
            ("DESCONHECIDO", 0),
        ):
            with self.subTest(status=status):
                result = evaluate_curricular_recommendation(self._history_input(status=status, hours=hours))
                self.assertEqual(result["status"], "INCONCLUSIVO")
                self.assertIsNone(result["hours"])

    def test_missing_rule_is_inconclusive(self) -> None:
        data = self._input(0)
        data = CurricularEvaluationInput(**{**data.__dict__, "rule": None}) if hasattr(data, "__dict__") else CurricularEvaluationInput(
            student_id=data.student_id,
            course_id=data.course_id,
            curriculum_id=data.curriculum_id,
            curricular_entity_id=data.curricular_entity_id,
            category=data.category,
            subtype=data.subtype,
            semester_or_period=data.semester_or_period,
            declared_hours=data.declared_hours,
            history_items=data.history_items,
            previously_credited_hours=data.previously_credited_hours,
            rule=None,
            rule_version=data.rule_version,
            reduction_claims=data.reduction_claims,
            history_snapshot_id=data.history_snapshot_id,
        )
        self.assertEqual(evaluate_curricular_recommendation(data)["reason_code"], "SEM_REGRA")

    def test_unmatched_rule_scope_is_inconclusive(self) -> None:
        data = self._input(0)
        rule = {**data.rule, "limits": [{"scope_kind": "CATEGORY", "scope_value": "other", "max_hours": 10}]}
        data = CurricularEvaluationInput(
            student_id=data.student_id,
            course_id=data.course_id,
            curriculum_id=data.curriculum_id,
            curricular_entity_id=data.curricular_entity_id,
            category=data.category,
            subtype=data.subtype,
            semester_or_period=data.semester_or_period,
            declared_hours=data.declared_hours,
            history_items=data.history_items,
            previously_credited_hours=data.previously_credited_hours,
            rule=rule,
            rule_version=data.rule_version,
            reduction_claims=data.reduction_claims,
            history_snapshot_id=data.history_snapshot_id,
        )
        self.assertEqual(evaluate_curricular_recommendation(data)["reason_code"], "DADOS_INSUFICIENTES")

    def test_reduction_claims_are_ordered_and_valid_within_limit(self) -> None:
        result = evaluate_curricular_recommendation(
            self._input(0, claims=({"code": "DOCUMENTARY_INELIGIBLE", "hours": 2},))
        )
        self.assertEqual(result["status"], "PARCIAL")
        self.assertEqual(result["hours"]["not_applied_hours"], 2)

    def test_unknown_reduction_claim_cause_is_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(
            self._input(0, claims=({"code": "UNKNOWN", "hours": 1},))
        )
        self.assertEqual(result["status"], "INCONCLUSIVO")
        self.assertIsNone(result["hours"])
        self.assertIn("UNKNOWN", result["explanation"])

    def test_invalid_reduction_claim_type_is_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(
            self._input(0, claims=({"code": 123, "hours": 1},))
        )
        self.assertEqual(result["status"], "INCONCLUSIVO")
        self.assertIsNone(result["hours"])

    def test_missing_reduction_claim_value_is_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(
            self._input(0, claims=({"code": "DOCUMENTARY_INELIGIBLE"},))
        )
        self.assertEqual(result["status"], "INCONCLUSIVO")
        self.assertIsNone(result["hours"])

    def test_textual_reduction_claim_hours_are_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(
            self._input(0, claims=({"code": "DOCUMENTARY_INELIGIBLE", "hours": "2"},))
        )
        self.assertEqual(result["status"], "INCONCLUSIVO")
        self.assertIsNone(result["hours"])

    def test_negative_reduction_claim_hours_are_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(
            self._input(0, claims=({"code": "DOCUMENTARY_INELIGIBLE", "hours": -1},))
        )
        self.assertEqual(result["status"], "INCONCLUSIVO")
        self.assertIsNone(result["hours"])

    def test_reduction_claim_above_declared_hours_is_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(
            self._input(0, claims=({"code": "DOCUMENTARY_INELIGIBLE", "hours": 11},))
        )
        self.assertEqual(result["status"], "INCONCLUSIVO")
        self.assertIsNone(result["hours"])

    def test_reduction_claim_above_applicable_balance_is_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(
            self._input(9, claims=({"code": "DOCUMENTARY_INELIGIBLE", "hours": 2},))
        )
        self.assertEqual(result["status"], "INCONCLUSIVO")
        self.assertIsNone(result["hours"])

    def test_reduction_claim_sum_above_applicable_balance_is_inconclusive(self) -> None:
        result = evaluate_curricular_recommendation(
            self._input(
                0,
                claims=(
                    {"code": "DOCUMENTARY_INELIGIBLE", "hours": 6},
                    {"code": "DOCUMENTARY_INELIGIBLE", "hours": 6},
                ),
            )
        )
        self.assertEqual(result["status"], "INCONCLUSIVO")
        self.assertIsNone(result["hours"])

    def test_invalid_reduction_claim_is_not_ignored_or_truncated(self) -> None:
        result = evaluate_curricular_recommendation(
            self._input(0, claims=({"code": "DOCUMENTARY_INELIGIBLE", "hours": 20},))
        )
        self.assertEqual(result["status"], "INCONCLUSIVO")
        self.assertIsNone(result["hours"])
        self.assertIn("excede", result["explanation"])


class ComparisonServiceTests(unittest.TestCase):
    def test_route_is_registered_as_read_only_get(self) -> None:
        app = create_app(database_dsn="postgresql://unused")
        routes = [
            route
            for route in app.routes
            if getattr(route, "path", None)
            == "/academic/validator-certificates/{certificate_id}/comparisons/{target_certificate_id}"
        ]
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0].methods, {"GET"})

    def test_public_schema_rejects_unknown_nested_fields(self) -> None:
        payload = _comparison_result().as_dict()
        payload["comparison_evidence"]["unexpected"] = "must be rejected"
        with self.assertRaises(ValidationError):
            OV203ComparisonResponse.model_validate(payload)

    def test_public_schema_rejects_positive_status_without_equivalent_and_with_inconclusive(self) -> None:
        payload = _comparison_result().as_dict()
        evidence = payload["comparison_evidence"]
        evidence["status"] = "HASH_IDENTICO_PRESENTE"
        evidence["pairs"][0]["hash_signal"] = "INCONCLUSIVO"
        evidence["counts"]["hash_different_count"] = 0
        evidence["counts"]["hash_inconclusive_count"] = 1
        with self.assertRaises(ValidationError):
            OV203ComparisonResponse.model_validate(payload)

    def test_public_schema_rejects_signal_count_map_divergence(self) -> None:
        payload = _comparison_result().as_dict()
        text_counts = payload["comparison_evidence"]["counts"]["text_by_status"]
        text_counts["AUSENTE"] = 0
        text_counts["IGUAL"] = 1
        with self.assertRaises(ValidationError):
            OV203ComparisonResponse.model_validate(payload)

    def test_public_schema_accepts_reconciled_equivalent_result(self) -> None:
        payload = _comparison_result().as_dict()
        evidence = payload["comparison_evidence"]
        evidence["status"] = "HASH_IDENTICO_PRESENTE"
        pair = evidence["pairs"][0]
        pair["hash_signal"] = "HASH_EQUIVALENTE"
        pair["target_file"]["hash"]["value"] = pair["base_file"]["hash"]["value"]
        evidence["counts"]["hash_different_count"] = 0
        evidence["counts"]["hash_equivalent_count"] = 1
        validated = OV203ComparisonResponse.model_validate(payload)
        self.assertEqual(validated.comparison_evidence.status, "HASH_IDENTICO_PRESENTE")

    def test_public_schema_accepts_reconciled_inconclusive_result(self) -> None:
        payload = _comparison_result().as_dict()
        evidence = payload["comparison_evidence"]
        evidence["status"] = "COMPARACAO_INCONCLUSIVA"
        evidence["reason_code"] = "HASH_INSUFICIENTE"
        pair = evidence["pairs"][0]
        pair["hash_signal"] = "INCONCLUSIVO"
        pair["base_file"]["hash"]["value"] = None
        pair["limitations"] = [{
            "code": "HASH_INSUFICIENTE",
            "message": "Hash insuficiente para verificacao segura.",
        }]
        evidence["counts"]["hash_different_count"] = 0
        evidence["counts"]["hash_inconclusive_count"] = 1
        validated = OV203ComparisonResponse.model_validate(payload)
        self.assertEqual(validated.comparison_evidence.reason_code, "HASH_INSUFICIENTE")

    def test_public_schema_preserves_reconciled_hash_divergence(self) -> None:
        validated = OV203ComparisonResponse.model_validate(_comparison_result().as_dict())
        evidence = validated.comparison_evidence
        self.assertEqual(evidence.status, "HASH_IDENTICO_AUSENTE")
        self.assertEqual(evidence.counts.hash_different_count, 1)
        self.assertEqual(evidence.pairs[0].hash_signal, "HASH_DIFERENTE")

    def test_success_persists_exactly_two_technical_events_atomically(self) -> None:
        content = b"certificate"
        digest = hashlib.sha256(content).hexdigest()
        reference = SimpleNamespace(
            original_filename="proof.pdf",
            mime_type="application/pdf",
            extension="pdf",
            size_bytes=len(content),
            content_hash_algorithm="sha256-v1",
            content_hash=digest,
            storage_reference="ev1_fixture",
        )
        file_item = SimpleNamespace(
            file_id="file-1",
            position=1,
            original_filename="proof.pdf",
            mime_type="application/pdf",
            extension="pdf",
            size_bytes=len(content),
        )

        def revision(certificate_id: str, revision_id: str):
            return SimpleNamespace(
                revision_id=revision_id,
                certificate_id=certificate_id,
                files=(file_item,),
                activity_title="Atividade",
                responsible_institution="Instituto",
                realization_year=2026,
                realization_month=1,
                declared_hours=10,
                reference_semester="2026.1",
                category_id="category",
                subtype=None,
                proof_type="Certificado",
                project_condition=SimpleNamespace(value="SEM_PROJETO"),
                project_name=None,
                scholarship_condition=SimpleNamespace(value="SEM_BOLSA"),
                academic_calculation_snapshot={},
            )

        details = {
            "base": SimpleNamespace(user_id="student", course_id="course", grade_id="curriculum"),
            "target": SimpleNamespace(user_id="student", course_id="course", grade_id="curriculum"),
        }

        class Repository:
            def get_validator_certificate_detail_by_course_ids(self, certificate_id, course_ids):
                return details["base" if certificate_id == "base-cert" else "target"]

            def list_certificate_revisions_by_course_ids(self, certificate_id, course_ids):
                revision_id = "base-revision" if certificate_id == "base-cert" else "target-revision"
                return [revision(certificate_id, revision_id)]

            def get_certificate_revision_file_by_course_ids(self, certificate_id, revision_id, course_ids, file_id=None):
                return reference

        class Storage:
            def read(self, storage_reference, *, expected_integrity):
                return EvidenceContent(
                    content=content,
                    integrity=EvidenceIntegrity(algorithm="sha256-v1", digest=digest),
                )

        connection = _AuditConnection()
        audit_writer = _AuditWriter()
        audit_service = AuditService(
            repository=object(),
            clock=lambda: datetime(2026, 10, 5, tzinfo=UTC),
            event_id_factory=iter(("event-1", "event-2")).__next__,
        )
        service = OV203ComparisonService(
            repository=Repository(),
            evidence_storage=Storage(),
            audit_service=audit_service,
            audit_writer=audit_writer,
            database_dsn="postgresql://unused",
        )

        with patch("backend.app.services.ov2_03.psycopg.connect", return_value=connection):
            result = service.compare(
                SimpleNamespace(user_id="validator"),
                certificate_id="base-cert",
                target_certificate_id="target-cert",
                base_revision_id="base-revision",
                target_revision_id="target-revision",
                course_ids=("course",),
                correlation_id="correlation-1",
            )

        self.assertIsNotNone(result)
        self.assertEqual(len(audit_writer.events), 2)
        self.assertEqual(
            [event.action_type for event in audit_writer.events],
            [
                "REDUNDANCY_CALCULATION_PREPARED",
                "REDUNDANCY_RECOMMENDATION_PREPARED",
            ],
        )
        self.assertTrue(connection.committed)
        self.assertFalse(connection.rolled_back)
        self.assertEqual(connection.cursor_calls, 1)
        self.assertEqual(len(connection.committed_events), 2)
        self.assertTrue(all(event.actor.kind.value == "USER" for event in audit_writer.events))
        self.assertTrue(all(event.entity_id == "base-cert" for event in audit_writer.events))

    def test_transaction_double_rolls_back_without_partial_events_on_cursor_error(self) -> None:
        connection = _AuditConnection(execute_error=RuntimeError("simulated persistence failure"))
        audit_writer = _AuditWriter()

        with self.assertRaisesRegex(RuntimeError, "simulated persistence failure"):
            with connection:
                with connection.cursor() as cursor:
                    cursor.execute("INSERT INTO snapshot", {})
                audit_writer.append_event_in_transaction(SimpleNamespace(event_id="event-1"), connection)

        self.assertFalse(connection.committed)
        self.assertTrue(connection.rolled_back)
        self.assertEqual(audit_writer.events, [])
        self.assertEqual(connection.committed_events, [])


class ComparisonAuthorizationTests(unittest.TestCase):
    def setUp(self) -> None:
        now = datetime(2026, 10, 5, tzinfo=UTC)
        self.account = UserAccount(
            user_id="validator",
            name="Validador",
            email="validator@example.test",
            profile=UserProfile.VALIDADOR,
            password_hash="stored-password-hash",
            status=AccountStatus.ATIVA,
            active=True,
            created_at=now,
            updated_at=now,
        )

    def _app(
        self,
        course_ids: list[str],
        comparison_service,
    ) -> tuple[object, object, object, SignedSessionService]:
        account_repository = _AccountRepository(self.account)
        scope_repository = _ScopeRepository(course_ids)
        capability_repository = _CapabilityRepository()
        scope_service = ValidatorCourseScopeService(
            repository=scope_repository,
            account_repository=account_repository,
            capability_repository=capability_repository,
        )
        app = create_app(database_dsn="postgresql://unused", session_secret="test-secret")
        session_service = SignedSessionService("test-secret")
        identity_service = IdentityConfirmationService(
            "postgresql://unused",
            InMemoryIdentityConfirmationSender(),
            environment_id="test-ov2-03",
            release_identity="test-ov2-03",
            origin_secret="test-ov2-03",
        )
        app.dependency_overrides[get_user_account_repository] = lambda: account_repository
        app.dependency_overrides[get_identity_confirmation_service] = lambda: identity_service
        app.dependency_overrides[get_session_service] = lambda: session_service
        app.dependency_overrides[get_validator_course_scope_service] = lambda: scope_service
        app.dependency_overrides[get_ov2_03_comparison_service] = lambda: comparison_service
        return app, account_repository, comparison_service, session_service

    def test_authenticated_validator_without_scope_gets_403_before_protected_read(self) -> None:
        comparison_service = _ComparisonServiceSpy()
        app, _account_repository, comparison_service, session_service = self._app([], comparison_service)
        token = session_service.create_session_token(self.account.user_id)
        client = TestClient(app)
        try:
            client.cookies.set("sgi_session", token)
            response = client.get(
                "/academic/validator-certificates/base/comparisons/target",
                params={"base_revision_id": "base-revision", "target_revision_id": "target-revision"},
            )
        finally:
            client.close()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(comparison_service.calls, 0)

    def test_missing_or_invalid_session_remains_401(self) -> None:
        comparison_service = _ComparisonServiceSpy()
        app, _account_repository, comparison_service, _session_service = self._app(["course"], comparison_service)
        client = TestClient(app)
        try:
            missing = client.get(
                "/academic/validator-certificates/base/comparisons/target",
                params={"base_revision_id": "base-revision", "target_revision_id": "target-revision"},
            )
            client.cookies.set("sgi_session", "invalid")
            invalid = client.get(
                "/academic/validator-certificates/base/comparisons/target",
                params={"base_revision_id": "base-revision", "target_revision_id": "target-revision"},
            )
        finally:
            client.close()
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(invalid.status_code, 401)
        self.assertEqual(comparison_service.calls, 0)

    def test_authorized_validator_reaches_comparison_service_success(self) -> None:
        comparison_service = _ComparisonServiceSpy(result=_comparison_result())
        app, _account_repository, comparison_service, session_service = self._app(["course"], comparison_service)
        token = session_service.create_session_token(self.account.user_id)
        client = TestClient(app)
        try:
            client.cookies.set("sgi_session", token)
            response = client.get(
                "/academic/validator-certificates/base/comparisons/target",
                params={"base_revision_id": "base-revision", "target_revision_id": "target-revision"},
            )
        finally:
            client.close()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(comparison_service.calls, 1)

    def _get_with_actual_service(self, service: OV203ComparisonService):
        app, _account_repository, _comparison_service, session_service = self._app(["course"], service)
        token = session_service.create_session_token(self.account.user_id)
        client = TestClient(app)
        client.cookies.set("sgi_session", token)
        response = client.get(
            "/academic/validator-certificates/base-cert/comparisons/target-cert",
            params={"base_revision_id": "base-revision", "target_revision_id": "target-revision"},
        )
        client.close()
        return response

    def test_iso_03_returns_404_before_files_or_history_for_incompatible_curriculum(self) -> None:
        repository = _ComparisonFixtureRepository(target_grade="other-curriculum")
        storage = _ComparisonFixtureStorage()
        service = _fixture_comparison_service(repository, storage)
        response = self._get_with_actual_service(service)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(storage.reads, [])
        self.assertEqual([kind for kind, *_ in repository.calls], ["detail", "detail"])

    def test_iso_04_returns_404_for_missing_file_relation_without_storage_read(self) -> None:
        repository = _ComparisonFixtureRepository(missing_revision=True)
        storage = _ComparisonFixtureStorage()
        service = _fixture_comparison_service(repository, storage)
        response = self._get_with_actual_service(service)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(storage.reads, [])
        self.assertIn(("revisions", "base-cert"), repository.calls)

    def test_iso_06_returns_404_for_file_from_incompatible_collection(self) -> None:
        repository = _ComparisonFixtureRepository(foreign_file=True)
        storage = _ComparisonFixtureStorage()
        service = _fixture_comparison_service(repository, storage)
        response = self._get_with_actual_service(service)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(storage.reads, [])
        self.assertEqual(repository.foreign_collection, {"foreign-file": "other-revision"})
        self.assertTrue(any(call[0] == "file" for call in repository.calls))

    def test_http_09_capture_validates_complete_inconclusive_schema_and_redaction(self) -> None:
        repository = _ComparisonFixtureRepository()
        storage = _ComparisonFixtureStorage({"safe-target-revision-file"})
        audit_writer = _AuditWriter()
        service = _fixture_comparison_service(repository, storage, audit_writer)
        app, _account_repository, _comparison_service, session_service = self._app(["course"], service)
        token = session_service.create_session_token(self.account.user_id)
        connection = _AuditConnection()
        with patch("backend.app.services.ov2_03.psycopg.connect", return_value=connection):
            client = TestClient(app)
            try:
                client.cookies.set("sgi_session", token)
                response = client.get(
                    "/academic/validator-certificates/base-cert/comparisons/target-cert",
                    params={"base_revision_id": "base-revision", "target_revision_id": "target-revision"},
                )
            finally:
                client.close()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(connection.cursor_calls, 1)
        self.assertTrue(connection.committed)
        self.assertFalse(connection.rolled_back)
        payload = response.json()
        validated = OV203ComparisonResponse.model_validate(payload)
        self.assertEqual(validated.comparison_evidence.status, "COMPARACAO_INCONCLUSIVA")
        self.assertEqual(validated.comparison_evidence.reason_code, "ARQUIVO_INDISPONIVEL")
        pair = validated.comparison_evidence.pairs[0]
        self.assertFalse(pair.target_file.content_available)
        self.assertIsNone(pair.target_file.hash.value)
        self.assertEqual(pair.hash_signal, "INCONCLUSIVO")
        self.assertEqual(len(validated.technical_audit.events), 2)
        self.assertEqual(len(audit_writer.events), 2)
        serialized = response.text
        for forbidden in ("storage_reference", "storage/", "stack trace", "password", "secret"):
            self.assertNotIn(forbidden, serialized.lower())


class _AccountRepository:
    def __init__(self, account: UserAccount) -> None:
        self.account = account

    def get(self, user_id: str) -> UserAccount | None:
        return self.account if user_id == self.account.user_id else None


class _ScopeRepository:
    def __init__(self, course_ids: list[str]) -> None:
        self.course_ids = course_ids

    def list_active_course_ids_for_validator(self, user_id: str) -> list[str]:
        return list(self.course_ids)


class _CapabilityRepository:
    def list_active_capabilities(self, user_id: str) -> frozenset[Capability]:
        return frozenset({Capability.VALIDATE_CERTIFICATES})


class _ComparisonServiceSpy:
    def __init__(self, result: ComparisonReadResult | None = None) -> None:
        self.result = result
        self.calls = 0

    def compare(self, *args, **kwargs):
        self.calls += 1
        if self.result is None:
            raise AssertionError("protected comparison read occurred after denied scope")
        return self.result


def _comparison_result() -> ComparisonReadResult:
    signal_counts = {"IGUAL": 1, "DIFERENTE": 0, "AUSENTE": 0, "INVALIDO": 0, "CONFLITANTE": 0}
    metadata_counts = {
        field: dict(signal_counts)
        for field in (
            "title", "responsible_institution", "realization_month_year", "declared_hours",
            "reference_semester", "category", "subtype", "proof_type", "project_name",
            "project_condition", "scholarship_condition",
        )
    }
    def file_payload(file_id: str, value: str) -> dict[str, object]:
        return {
            "file_id": file_id,
            "name": f"{file_id}.pdf",
            "mime_type": "application/pdf",
            "extension": "pdf",
            "size_bytes": 1,
            "content_available": True,
            "hash": {
                "algorithm": "sha256-v1",
                "version": "1",
                "value": value,
                "size_bytes": 1,
                "origin": "PERSISTED_VERIFIED",
                "reusable": True,
                "recalculate_when": "NEVER",
            },
        }
    return ComparisonReadResult(
        correlation_id="correlation-1",
        base={"certificate_id": "base", "revision_id": "base-revision"},
        target={"certificate_id": "target", "revision_id": "target-revision"},
        comparison_evidence={
            "status": "HASH_IDENTICO_AUSENTE",
            "reason_code": None,
            "mechanism": {"id": "OV2-03-CMP-1", "version": "1", "hash_algorithm": "SHA-256"},
            "pairs": [{
                "base_file": file_payload("base-file", "a" * 64),
                "target_file": file_payload("target-file", "b" * 64),
                "hash_signal": "HASH_DIFERENTE",
                "metadata_signals": {field: "IGUAL" for field in metadata_counts},
                "text_signal": "AUSENTE",
                "limitations": [],
            }],
            "counts": {
                "pair_count": 1,
                "hash_equivalent_count": 0,
                "hash_different_count": 1,
                "hash_inconclusive_count": 0,
                "metadata_by_status": metadata_counts,
                "text_by_status": {"IGUAL": 0, "DIFERENTE": 0, "AUSENTE": 1, "INVALIDO": 0, "CONFLITANTE": 0},
            },
        },
        redundancy_recommendation={
            "status": "INCONCLUSIVO",
            "reason_code": "SEM_REGRA",
            "hours": None,
            "rule": None,
            "history_items_considered": [],
            "reduction_causes": [],
            "explanation": "Sem regra.",
            "institutional_conclusion": False,
            "human_decision_pending": True,
        },
        limitations=[],
        technical_audit={
            "event_types": ["REDUNDANCY_CALCULATION_PREPARED", "REDUNDANCY_RECOMMENDATION_PREPARED"],
            "events": [
                {"event_type": "REDUNDANCY_CALCULATION_PREPARED", "event_id": "event-1", "occurred_at": "2026-10-05T00:00:00Z"},
                {"event_type": "REDUNDANCY_RECOMMENDATION_PREPARED", "event_id": "event-2", "occurred_at": "2026-10-05T00:00:00Z"},
            ],
        },
    )


if __name__ == "__main__":
    unittest.main()
