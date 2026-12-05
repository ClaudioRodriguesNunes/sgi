from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Protocol


SHA256_V1 = "sha256-v1"
_SHA256_DIGEST = re.compile(r"[0-9a-f]{64}")


class EvidenceStorageError(RuntimeError):
    """Base error for safe, adapter-independent evidence storage failures."""


class InvalidEvidenceReferenceError(EvidenceStorageError):
    """Raised when a storage reference is malformed or unsupported."""


class EvidenceNotFoundError(EvidenceStorageError):
    """Raised when an opaque reference has no readable object."""


class EvidenceIntegrityError(EvidenceStorageError):
    """Raised when stored bytes do not match their persisted integrity metadata."""


class EvidenceReferenceCollisionError(EvidenceStorageError):
    """Raised when a destination reference already contains different bytes."""


@dataclass(frozen=True, slots=True)
class EvidenceIntegrity:
    algorithm: str
    digest: str

    def __post_init__(self) -> None:
        if self.algorithm != SHA256_V1 or not _SHA256_DIGEST.fullmatch(self.digest):
            raise EvidenceIntegrityError("Metadados de integridade inválidos.")


@dataclass(frozen=True, slots=True)
class StoredEvidence:
    reference: str
    integrity: EvidenceIntegrity
    size_bytes: int


@dataclass(frozen=True, slots=True)
class EvidenceContent:
    content: bytes
    integrity: EvidenceIntegrity

    @property
    def size_bytes(self) -> int:
        return len(self.content)


@dataclass(frozen=True, slots=True)
class EvidenceVerification:
    exists: bool
    integrity: EvidenceIntegrity | None = None
    size_bytes: int | None = None


class EvidenceStorage(Protocol):
    """Small storage port whose public contract never transports physical paths."""

    def allocate_reference(self) -> str:
        """Return a new opaque destination reference."""

    def store(self, content: bytes) -> StoredEvidence:
        """Persist bytes and return their opaque reference and verified integrity."""

    def read(
        self,
        reference: str,
        *,
        expected_integrity: EvidenceIntegrity | None,
    ) -> EvidenceContent:
        """Read bytes and verify them when persisted integrity is available."""

    def copy(
        self,
        source_reference: str,
        destination_reference: str,
        *,
        expected_integrity: EvidenceIntegrity,
    ) -> StoredEvidence:
        """Copy to an explicit destination and verify it before success."""

    def delete(self, reference: str) -> bool:
        """Delete idempotently; return whether an object was present."""

    def verify(
        self,
        reference: str,
        *,
        expected_integrity: EvidenceIntegrity | None,
    ) -> EvidenceVerification:
        """Report existence and verify integrity without revealing location."""
