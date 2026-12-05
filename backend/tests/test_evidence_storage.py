from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from backend.app.infrastructure.evidence_storage import (
    LocalEvidenceStorage,
    legacy_reference_for_file_id,
)
from backend.app.services.evidence_storage import (
    EvidenceIntegrity,
    EvidenceIntegrityError,
    EvidenceNotFoundError,
    InvalidEvidenceReferenceError,
    SHA256_V1,
)


class LocalEvidenceStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="sgi_evidence_storage_")
        self.root = Path(self.temporary.name)
        self.storage = LocalEvidenceStorage(self.root)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_store_read_verify_and_hash_use_effectively_stored_bytes(self) -> None:
        content = b"%PDF-1.4\nconteudo integro"

        stored = self.storage.store(content)
        loaded = self.storage.read(
            stored.reference,
            expected_integrity=stored.integrity,
        )
        verification = self.storage.verify(
            stored.reference,
            expected_integrity=stored.integrity,
        )

        self.assertRegex(stored.reference, r"^ev1_[0-9a-f]{32}$")
        self.assertNotIn(str(self.root), stored.reference)
        self.assertEqual(stored.integrity.algorithm, SHA256_V1)
        self.assertEqual(stored.integrity.digest, hashlib.sha256(content).hexdigest())
        self.assertEqual(loaded.content, content)
        self.assertTrue(verification.exists)
        self.assertEqual(verification.integrity, stored.integrity)
        self.assertEqual(verification.size_bytes, len(content))

    def test_copy_is_verified_and_idempotent_for_same_destination(self) -> None:
        source = self.storage.store(b"evidencia para copia")
        destination = self.storage.allocate_reference()

        first = self.storage.copy(
            source.reference,
            destination,
            expected_integrity=source.integrity,
        )
        second = self.storage.copy(
            source.reference,
            destination,
            expected_integrity=source.integrity,
        )

        self.assertEqual(first, second)
        self.assertEqual(
            self.storage.read(
                destination,
                expected_integrity=source.integrity,
            ).content,
            b"evidencia para copia",
        )
        self.assertEqual(len(list(self.root.rglob("*.bin"))), 2)

    def test_delete_is_idempotent_and_missing_read_is_explicit(self) -> None:
        stored = self.storage.store(b"conteudo removivel")

        self.assertTrue(self.storage.delete(stored.reference))
        self.assertFalse(self.storage.delete(stored.reference))
        self.assertFalse(
            self.storage.verify(
                stored.reference,
                expected_integrity=stored.integrity,
            ).exists
        )
        with self.assertRaises(EvidenceNotFoundError):
            self.storage.read(
                stored.reference,
                expected_integrity=stored.integrity,
            )

    def test_invalid_or_traversal_reference_never_reaches_filesystem(self) -> None:
        for reference in (
            "../evidence.pdf",
            "ev1_../../outside",
            "file:///tmp/evidence.pdf",
            "ev1_not-hex",
        ):
            with self.subTest(reference=reference):
                with self.assertRaises(InvalidEvidenceReferenceError):
                    self.storage.read(reference, expected_integrity=None)

    def test_corruption_is_detected_before_read_or_copy_succeeds(self) -> None:
        stored = self.storage.store(b"conteudo original")
        [physical_file] = list(self.root.rglob("*.bin"))
        physical_file.write_bytes(b"conteudo alterado")
        destination = self.storage.allocate_reference()

        with self.assertRaises(EvidenceIntegrityError):
            self.storage.read(
                stored.reference,
                expected_integrity=stored.integrity,
            )
        with self.assertRaises(EvidenceIntegrityError):
            self.storage.copy(
                stored.reference,
                destination,
                expected_integrity=stored.integrity,
            )
        self.assertFalse(
            self.storage.verify(destination, expected_integrity=None).exists
        )

    def test_legacy_reference_is_resolved_only_inside_configured_root(self) -> None:
        legacy_id = "legacy-file-1"
        legacy_file = self.root / "student" / "metadata" / "legacy.pdf"
        legacy_file.parent.mkdir(parents=True)
        legacy_file.write_bytes(b"%PDF-1.4\nlegado")
        storage = LocalEvidenceStorage(
            self.root,
            legacy_path_resolver=lambda file_id: (
                str(legacy_file) if file_id == legacy_id else None
            ),
        )
        reference = legacy_reference_for_file_id(legacy_id)

        loaded = storage.read(reference, expected_integrity=None)

        self.assertEqual(loaded.content, b"%PDF-1.4\nlegado")
        self.assertEqual(
            loaded.integrity,
            EvidenceIntegrity(
                algorithm=SHA256_V1,
                digest=hashlib.sha256(loaded.content).hexdigest(),
            ),
        )

    def test_legacy_resolver_cannot_escape_configured_root(self) -> None:
        with tempfile.NamedTemporaryFile() as outside:
            storage = LocalEvidenceStorage(
                self.root,
                legacy_path_resolver=lambda _file_id: outside.name,
            )
            with self.assertRaises(InvalidEvidenceReferenceError):
                storage.read(
                    legacy_reference_for_file_id("legacy-file-2"),
                    expected_integrity=None,
                )
