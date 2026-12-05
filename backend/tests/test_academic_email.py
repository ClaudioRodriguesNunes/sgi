from __future__ import annotations

import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from backend.app.services.academic_email import (
    ACADEMIC_EMAIL_BACKOFF_BASE_SECONDS,
    ACADEMIC_EMAIL_BACKOFF_CAP_SECONDS,
    ACADEMIC_EMAIL_DEADLINE_SECONDS,
    ACADEMIC_EMAIL_LEASE_SECONDS,
    ACADEMIC_EMAIL_MAX_ATTEMPTS,
    ACADEMIC_EMAIL_TIMEOUT_SECONDS,
    AcademicEmailFailureKind,
    AcademicEmailGateBlockedError,
    AcademicEmailIdentityNotConfirmedError,
    AcademicEmailMessage,
    GateBlockedAcademicEmailSender,
    classify_bounce_status,
    classify_smtp_response,
)
from backend.app.services.identity_confirmation import (
    ConfirmationState,
    IdentityContractResult,
)
from backend.app.services.notifications import NotificationService
from backend.app.services.operations import OperationalService
from backend.app.domain.academic import CurricularRequirementNature
from backend.app.domain.certificates import (
    CertificateDocenteStatus,
    CertificateInstitutionalStatus,
    ValidatorCertificateDetail,
)


class _RecordingIdentityResolver:
    def __init__(self, *results: IdentityContractResult) -> None:
        self.results = list(results)
        self.calls: list[dict[str, str]] = []

    def query_contract(self, **kwargs: str) -> IdentityContractResult:
        self.calls.append(kwargs)
        return self.results[min(len(self.calls) - 1, len(self.results) - 1)]


class _MinimalOperationalRepository:
    def get_recipient_email(self, user_id: str) -> str | None:
        return "student@id.uff.br"


class _RecordingNotificationRepository:
    def __init__(self) -> None:
        self.events = []

    def save_notification_event(self, event):
        self.events.append(event)
        return event


class AcademicEmailBoundaryTests(unittest.TestCase):
    def test_gate_blocked_sender_never_attempts_delivery(self) -> None:
        message = AcademicEmailMessage(
            recipient_user_id="user-1",
            recipient_address="recipient@example.invalid",
            subject="Mensagem mínima",
            body="Conteúdo mínimo não persistido.",
            correlation_id="corr-1",
            occurrence_key="occurrence-1",
        )

        with self.assertRaisesRegex(
            AcademicEmailGateBlockedError,
            "GAT-V1-008",
        ):
            GateBlockedAcademicEmailSender().send(message)

    def test_approved_operational_policy_is_explicit(self) -> None:
        self.assertEqual(ACADEMIC_EMAIL_MAX_ATTEMPTS, 4)
        self.assertEqual(ACADEMIC_EMAIL_DEADLINE_SECONDS, 3600)
        self.assertEqual(ACADEMIC_EMAIL_TIMEOUT_SECONDS, 600)
        self.assertEqual(ACADEMIC_EMAIL_BACKOFF_BASE_SECONDS, 60)
        self.assertEqual(ACADEMIC_EMAIL_BACKOFF_CAP_SECONDS, 300)
        self.assertEqual(ACADEMIC_EMAIL_LEASE_SECONDS, 720)

    def test_smtp_and_bounce_classification_never_retries_ambiguous_delivery(self) -> None:
        self.assertEqual(
            classify_smtp_response(451).kind,
            AcademicEmailFailureKind.TRANSIENT,
        )
        self.assertTrue(classify_smtp_response(451).retryable)
        self.assertEqual(
            classify_smtp_response(550).kind,
            AcademicEmailFailureKind.PERMANENT,
        )
        self.assertFalse(classify_smtp_response(550).retryable)
        self.assertEqual(
            classify_smtp_response(250, after_data=True).kind,
            AcademicEmailFailureKind.ACCEPTED,
        )
        self.assertEqual(
            classify_bounce_status("4.7.0").kind,
            AcademicEmailFailureKind.TRANSIENT,
        )
        self.assertFalse(classify_bounce_status("4.7.0").retryable)
        self.assertEqual(
            classify_bounce_status("5.1.1").kind,
            AcademicEmailFailureKind.PERMANENT,
        )

    def test_dispatch_revalidates_the_versioned_identity_contract(self) -> None:
        confirmed = IdentityContractResult(
            contract_version="1.0",
            account_id="student-1",
            normalized_email="student@id.uff.br",
            confirmation_state=ConfirmationState.CONFIRMADO,
            identity_version=7,
            evaluated_at=datetime.now(UTC),
        )
        resolver = _RecordingIdentityResolver(confirmed, confirmed)
        service = OperationalService(
            _MinimalOperationalRepository(),
            notification_repository=object(),
            academic_identity_resolver=resolver,
        )

        result = service._revalidate_academic_identity(
            account_id="student-1",
            recipient_address="Student@ID.UFF.BR",
        )

        self.assertEqual(result.identity_version, 7)
        self.assertEqual(len(resolver.calls), 2)
        self.assertEqual(resolver.calls[0]["contract_version"], "1.0")
        self.assertEqual(resolver.calls[0]["normalized_email"], "student@id.uff.br")

    def test_dispatch_rejects_pending_or_changed_identity(self) -> None:
        pending = IdentityContractResult(
            contract_version="1.0",
            account_id="student-1",
            normalized_email="student@id.uff.br",
            confirmation_state=ConfirmationState.PENDENTE,
            identity_version=7,
            evaluated_at=datetime.now(UTC),
        )
        confirmed_v8 = IdentityContractResult(
            contract_version="1.0",
            account_id="student-1",
            normalized_email="student@id.uff.br",
            confirmation_state=ConfirmationState.CONFIRMADO,
            identity_version=8,
            evaluated_at=datetime.now(UTC),
        )
        pending_service = OperationalService(
            _MinimalOperationalRepository(),
            notification_repository=object(),
            academic_identity_resolver=_RecordingIdentityResolver(pending, pending),
        )
        with self.assertRaises(AcademicEmailIdentityNotConfirmedError) as pending_error:
            pending_service._revalidate_academic_identity(
                account_id="student-1",
                recipient_address="student@id.uff.br",
            )
        self.assertEqual(pending_error.exception.code, "IDENTITY_NOT_CONFIRMED")

        changed_service = OperationalService(
            _MinimalOperationalRepository(),
            notification_repository=object(),
            academic_identity_resolver=_RecordingIdentityResolver(
                confirmed_v8,
                IdentityContractResult(
                    contract_version="1.0",
                    account_id="student-1",
                    normalized_email="student@id.uff.br",
                    confirmation_state=ConfirmationState.CONFIRMADO,
                    identity_version=9,
                    evaluated_at=datetime.now(UTC),
                ),
            ),
        )
        with self.assertRaises(AcademicEmailIdentityNotConfirmedError) as changed_error:
            changed_service._revalidate_academic_identity(
                account_id="student-1",
                recipient_address="student@id.uff.br",
            )
        self.assertEqual(
            changed_error.exception.code,
            "IDENTITY_REVALIDATION_MISMATCH",
        )

    def test_worker_wiring_uses_academic_smtp_only_when_configured(self) -> None:
        from backend.app.services.academic_email import SmtpAcademicEmailSender
        from backend.app.worker import build_worker_service

        with patch.dict(
            "os.environ",
            {
                "SGI_ACADEMIC_SMTP_HOST": "mailpit",
                "SGI_ACADEMIC_SMTP_PORT": "2525",
                "SGI_ACADEMIC_SMTP_USERNAME": "synthetic-user",
                "SGI_ACADEMIC_SMTP_PASSWORD": "synthetic-password",
                "SGI_ACADEMIC_EMAIL_FROM": "no-reply@sgi.test",
            },
            clear=False,
        ):
            service = build_worker_service("postgresql://synthetic")
        self.assertIsInstance(service._academic_email_sender, SmtpAcademicEmailSender)

        with patch.dict(
            "os.environ",
            {
                "SGI_ACADEMIC_SMTP_HOST": "",
                "SGI_ACADEMIC_SMTP_USERNAME": "",
                "SGI_ACADEMIC_SMTP_PASSWORD": "",
            },
            clear=False,
        ):
            blocked_service = build_worker_service("postgresql://synthetic")
        self.assertIsInstance(
            blocked_service._academic_email_sender,
            GateBlockedAcademicEmailSender,
        )

    def test_fallback_docente_notification_redacts_justification_excerpt(self) -> None:
        repository = _RecordingNotificationRepository()
        service = NotificationService(repository=repository)
        justification = "  motivo   acadêmico " * 80
        detail = ValidatorCertificateDetail(
            certificate_id="certificate-1",
            student_name="Aluno",
            student_enrollment="20260001",
            course_name="Curso",
            course_code="CURSO",
            grade_name="Grade",
            category_id="AC",
            category_nature=CurricularRequirementNature.AC,
            subtype=None,
            activity_title="Atividade",
            declared_hours=10,
            realization_month=1,
            realization_year=2026,
            reference_semester="2026.1",
            responsible_institution="Instituição",
            proof_type="Declaração",
            original_filename="arquivo.pdf",
            file_extension="pdf",
            file_size_bytes=10,
            file_mime_type="application/pdf",
            file_uploaded_at=datetime.now(UTC),
            file_available=False,
            docente_status=CertificateDocenteStatus.RECUSADO,
            institutional_status=CertificateInstitutionalStatus.SEM_ENCAMINHAMENTO_INSTITUCIONAL,
            homologated_hours=0,
            decision_justification=justification,
            decision_author_name="Validador",
            decided_at=datetime.now(UTC),
            decision_history=(),
            institutional_forwarding=None,
            submitted_at=datetime.now(UTC),
            user_id="student-1",
            course_id="course-1",
            grade_id="grade-1",
            revision_id="revision-1",
        )

        event = service.notify_docente_status_changed(detail)

        expected = " ".join(justification.strip().split())[:300]
        self.assertEqual(event.event_reason, expected)
        self.assertEqual(len(event.event_reason), 300)
        self.assertNotEqual(event.event_reason, justification)


if __name__ == "__main__":
    unittest.main()
