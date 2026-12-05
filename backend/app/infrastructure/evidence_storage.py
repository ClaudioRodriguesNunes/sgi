from __future__ import annotations

import base64
import hashlib
from pathlib import Path
import re
from typing import Callable
from uuid import uuid4

from backend.app.services.evidence_storage import (
    EvidenceContent,
    EvidenceIntegrity,
    EvidenceIntegrityError,
    EvidenceNotFoundError,
    EvidenceReferenceCollisionError,
    EvidenceStorageError,
    EvidenceVerification,
    InvalidEvidenceReferenceError,
    SHA256_V1,
    StoredEvidence,
)


_NEW_REFERENCE = re.compile(r"ev1_[0-9a-f]{32}")
_LEGACY_REFERENCE = re.compile(r"legacy_v0_([A-Za-z0-9_-]+)")
LegacyPathResolver = Callable[[str], str | None]


def legacy_reference_for_file_id(file_id: str) -> str:
    encoded = base64.urlsafe_b64encode(file_id.encode("utf-8")).decode("ascii")
    return f"legacy_v0_{encoded.rstrip('=')}"


class LocalEvidenceStorage:
    """Configurable local adapter used only as the authorized development proof."""

    def __init__(
        self,
        root: Path,
        *,
        legacy_path_resolver: LegacyPathResolver | None = None,
    ) -> None:
        self._root = root.resolve()
        self._legacy_path_resolver = legacy_path_resolver

    def allocate_reference(self) -> str:
        return f"ev1_{uuid4().hex}"

    def store(self, content: bytes) -> StoredEvidence:
        for _ in range(8):
            reference = self.allocate_reference()
            target = self._new_reference_path(reference)
            try:
                self._write_new(target, content)
            except FileExistsError:
                continue
            return self._verified_stored_evidence(reference, content)
        raise EvidenceReferenceCollisionError(
            "Não foi possível alocar uma referência de armazenamento única."
        )

    def read(
        self,
        reference: str,
        *,
        expected_integrity: EvidenceIntegrity | None,
    ) -> EvidenceContent:
        path = self._resolve_reference(reference)
        try:
            content = path.read_bytes()
        except FileNotFoundError as exc:
            raise EvidenceNotFoundError(
                "Evidência armazenada não encontrada."
            ) from exc
        except OSError as exc:
            raise EvidenceStorageError(
                "Evidência armazenada não pôde ser lida."
            ) from exc

        integrity = self._integrity(content)
        if expected_integrity is not None and integrity != expected_integrity:
            raise EvidenceIntegrityError(
                "A integridade da evidência armazenada não pôde ser confirmada."
            )
        return EvidenceContent(content=content, integrity=integrity)

    def copy(
        self,
        source_reference: str,
        destination_reference: str,
        *,
        expected_integrity: EvidenceIntegrity,
    ) -> StoredEvidence:
        source = self.read(
            source_reference,
            expected_integrity=expected_integrity,
        )
        destination = self._new_reference_path(destination_reference)
        try:
            self._write_new(destination, source.content)
        except FileExistsError:
            try:
                existing = self.read(
                    destination_reference,
                    expected_integrity=expected_integrity,
                )
            except (EvidenceIntegrityError, EvidenceNotFoundError) as exc:
                raise EvidenceReferenceCollisionError(
                    "A referência de destino já existe com conteúdo incompatível."
                ) from exc
            return StoredEvidence(
                reference=destination_reference,
                integrity=existing.integrity,
                size_bytes=existing.size_bytes,
            )

        copied = self.read(
            destination_reference,
            expected_integrity=expected_integrity,
        )
        if copied.content != source.content:
            try:
                destination.unlink(missing_ok=True)
            finally:
                raise EvidenceIntegrityError(
                    "A cópia da evidência não pôde ser verificada."
                )
        return StoredEvidence(
            reference=destination_reference,
            integrity=copied.integrity,
            size_bytes=copied.size_bytes,
        )

    def delete(self, reference: str) -> bool:
        path = self._resolve_reference(reference)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise EvidenceStorageError(
                "Evidência armazenada não pôde ser removida."
            ) from exc
        return True

    def restore(
        self,
        reference: str,
        content: bytes,
        *,
        expected_integrity: EvidenceIntegrity,
    ) -> StoredEvidence:
        """Restore one opaque object without exposing its physical location."""
        observed = self._integrity(content)
        if observed != expected_integrity:
            raise EvidenceIntegrityError("O objeto restaurado não corresponde ao manifesto.")
        target = self._resolve_reference(reference)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as restored_file:
                restored_file.write(content)
                restored_file.flush()
        except FileExistsError:
            existing = self.read(reference, expected_integrity=expected_integrity)
            return StoredEvidence(
                reference=reference,
                integrity=existing.integrity,
                size_bytes=existing.size_bytes,
            )
        except OSError as exc:
            raise EvidenceStorageError("O objeto restaurado não pôde ser persistido.") from exc
        return self._verified_stored_evidence(reference, content)

    def verify(
        self,
        reference: str,
        *,
        expected_integrity: EvidenceIntegrity | None,
    ) -> EvidenceVerification:
        try:
            content = self.read(reference, expected_integrity=expected_integrity)
        except EvidenceNotFoundError:
            return EvidenceVerification(exists=False)
        return EvidenceVerification(
            exists=True,
            integrity=content.integrity,
            size_bytes=content.size_bytes,
        )

    def list_references(self) -> tuple[str, ...]:
        """List opaque objects in the configured local root for reconciliation."""
        objects_root = self._root / "objects"
        if not objects_root.exists():
            return ()
        references = {
            candidate.name.removesuffix(".bin")
            for candidate in objects_root.rglob("*.bin")
            if _NEW_REFERENCE.fullmatch(candidate.name.removesuffix(".bin"))
        }
        return tuple(sorted(references))

    def _verified_stored_evidence(
        self,
        reference: str,
        expected_content: bytes,
    ) -> StoredEvidence:
        expected_integrity = self._integrity(expected_content)
        try:
            stored = self.read(reference, expected_integrity=expected_integrity)
        except EvidenceStorageError:
            try:
                self._new_reference_path(reference).unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return StoredEvidence(
            reference=reference,
            integrity=stored.integrity,
            size_bytes=stored.size_bytes,
        )

    def _write_new(self, target: Path, content: bytes) -> None:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stored_file:
                stored_file.write(content)
                stored_file.flush()
        except FileExistsError:
            raise
        except OSError as exc:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise EvidenceStorageError(
                "Evidência não pôde ser persistida no armazenamento local."
            ) from exc

    def _resolve_reference(self, reference: str) -> Path:
        if _NEW_REFERENCE.fullmatch(reference):
            return self._new_reference_path(reference)
        legacy_match = _LEGACY_REFERENCE.fullmatch(reference)
        if legacy_match is None:
            raise InvalidEvidenceReferenceError(
                "Referência de armazenamento inválida."
            )
        if self._legacy_path_resolver is None:
            raise EvidenceNotFoundError(
                "Evidência histórica não possui localização resolvível."
            )
        file_id = self._decode_legacy_file_id(legacy_match.group(1))
        resolved = self._legacy_path_resolver(file_id)
        if resolved is None:
            raise EvidenceNotFoundError(
                "Evidência histórica não encontrada."
            )
        return self._confined_path(Path(resolved))

    def _new_reference_path(self, reference: str) -> Path:
        if _NEW_REFERENCE.fullmatch(reference) is None:
            raise InvalidEvidenceReferenceError(
                "Referência de armazenamento inválida."
            )
        return self._confined_path(
            self._root / "objects" / reference[4:6] / f"{reference}.bin"
        )

    def _confined_path(self, candidate: Path) -> Path:
        resolved = candidate.resolve()
        try:
            resolved.relative_to(self._root)
        except ValueError as exc:
            raise InvalidEvidenceReferenceError(
                "Referência de armazenamento inválida."
            ) from exc
        return resolved

    @staticmethod
    def _decode_legacy_file_id(encoded: str) -> str:
        padding = "=" * (-len(encoded) % 4)
        try:
            return base64.b64decode(
                encoded + padding,
                altchars=b"-_",
                validate=True,
            ).decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise InvalidEvidenceReferenceError(
                "Referência de armazenamento inválida."
            ) from exc

    @staticmethod
    def _integrity(content: bytes) -> EvidenceIntegrity:
        return EvidenceIntegrity(
            algorithm=SHA256_V1,
            digest=hashlib.sha256(content).hexdigest(),
        )
