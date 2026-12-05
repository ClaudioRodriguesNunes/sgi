from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class AcademicSubmissionStatus(StrEnum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    UNDER_REVIEW = "UNDER_REVIEW"
    NEEDS_INFORMATION = "NEEDS_INFORMATION"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


FINAL_SUBMISSION_STATUSES = frozenset(
    {AcademicSubmissionStatus.APPROVED, AcademicSubmissionStatus.REJECTED}
)


class SubmissionError(ValueError):
    """Base error for the PO-004 submission aggregate."""


class SubmissionPermissionError(SubmissionError):
    pass


class SubmissionNotFoundError(SubmissionError):
    pass


class InvalidSubmissionError(SubmissionError):
    pass


class SubmissionStateError(SubmissionError):
    pass


class SubmissionVersionConflictError(SubmissionError):
    pass


class InvalidSubmissionEvidenceError(SubmissionError):
    pass


@dataclass(frozen=True, slots=True)
class AcademicSubmission:
    submission_id: str
    student_user_id: str
    binding_id: str
    course_id: str
    grade_id: str
    activity_id: str
    activity_version_id: str
    form_data: dict[str, object]
    observations: str | None
    status: AcademicSubmissionStatus
    state_version: int
    created_at: datetime
    updated_at: datetime
    submitted_at: datetime | None = None
    decided_at: datetime | None = None
    recognized_hours: int = 0
    decision_reason: str | None = None


@dataclass(frozen=True, slots=True)
class SubmissionEvidence:
    evidence_id: str
    submission_id: str
    position: int
    original_filename: str
    storage_reference: str
    content_hash_algorithm: str
    content_hash: str
    extension: str
    size_bytes: int
    mime_type: str
    uploaded_at: datetime
    complement_request_id: str | None = None
    replaces_evidence_id: str | None = None


@dataclass(frozen=True, slots=True)
class SubmissionComplementRequest:
    request_id: str
    submission_id: str
    requested_by: str
    requested_at: datetime
    requested_form_fields: tuple[str, ...]
    request_evidence: bool
    request_observations: bool
    instruction: str
    round_number: int
    response_id: str | None = None
    responded_at: datetime | None = None
    previous_form_data: dict[str, object] | None = None
    response_form_data: dict[str, object] | None = None
    previous_observations: str | None = None
    response_observations: str | None = None
    result_observations: str | None = None
    response_evidence_id: str | None = None


@dataclass(frozen=True, slots=True)
class SubmissionDecisionSnapshot:
    snapshot_id: str
    submission_id: str
    event_id: str
    outcome: AcademicSubmissionStatus
    recognized_hours: int
    snapshot: dict[str, object]
    decided_by: str
    decided_at: datetime


@dataclass(frozen=True, slots=True)
class SubmissionTimelineEntry:
    event_id: str
    submission_id: str
    event_type: str
    previous_status: AcademicSubmissionStatus | None
    new_status: AcademicSubmissionStatus
    actor_user_id: str
    reason: str | None
    occurred_at: datetime
    state_version: int
