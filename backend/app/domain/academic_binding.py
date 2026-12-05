from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class AcademicBindingStatus(StrEnum):
    PENDING_CONFIRMATION = "PENDING_CONFIRMATION"
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"


class EnrollmentDerivationStatus(StrEnum):
    PARTIAL = "PARTIAL"
    INDETERMINATE = "INDETERMINATE"


class CurriculumMigrationStatus(StrEnum):
    REQUESTED = "REQUESTED"
    NEEDS_INFORMATION = "NEEDS_INFORMATION"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True)
class AcademicBinding:
    binding_id: str
    student_user_id: str
    enrollment_raw: str
    status: AcademicBindingStatus
    derivation_status: EnrollmentDerivationStatus
    derivation_rule: str
    derived_data: dict[str, object]
    course_id: str | None
    initial_grade_id: str | None
    current_grade_id: str | None
    confirmed_by: str | None
    confirmed_at: datetime | None
    rejection_reason: str | None
    state_version: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class CurriculumMigrationRequest:
    request_id: str
    binding_id: str
    student_user_id: str
    course_id: str
    source_grade_id: str
    target_grade_id: str
    state: CurriculumMigrationStatus
    justification: str
    student_complement: str | None
    requested_by: str
    requested_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    decision_justification: str | None
    state_version: int
    created_at: datetime
    updated_at: datetime
