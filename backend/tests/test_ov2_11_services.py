from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
import tempfile
import unittest

from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.authorization import Capability
from backend.app.infrastructure.artifact_storage import LocalArtifactStorage
from backend.app.infrastructure.evidence_storage import LocalEvidenceStorage
from backend.app.services.acex_inventory import AcExInventoryService
from backend.app.services.recovery import LocalRecoveryService
from backend.app.services.retention import (
    RetentionArtifactClass,
    RetentionCandidate,
    RetentionAuthorizationError,
    RetentionPolicyState,
    RetentionService,
    default_retention_policy,
)


class RetentionServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 10, 18, tzinfo=UTC)

    def test_dry_run_is_stable_and_preserves_blocked_states(self) -> None:
        service = RetentionService(default_retention_policy())
        candidates = [
            RetentionCandidate(
                reference="draft-old",
                artifact_class=RetentionArtifactClass.DRAFT,
                state="NEVER_SUBMITTED",
                last_activity_at=self.now - timedelta(days=366),
            ),
            RetentionCandidate(
                reference="pending",
                artifact_class=RetentionArtifactClass.ORIGINAL,
                state="PENDING",
                occurred_at=self.now - timedelta(days=500),
            ),
        ]
        first = service.dry_run(candidates, reference_at=self.now)
        second = service.dry_run(reversed(candidates), reference_at=self.now)
        self.assertEqual(first.to_sanitized_dict(), second.to_sanitized_dict())
        self.assertEqual(first.counts["eligible"], 1)
        decision_by_reference = {item.reference: item for item in first.decisions}
        self.assertEqual(decision_by_reference["pending"].action, "PRESERVE")

    def test_provisional_policy_never_applies_real_discard(self) -> None:
        service = RetentionService(
            default_retention_policy(RetentionPolicyState.PROVISIONAL),
            delete_reference=lambda *_: True,
        )
        dry_run = service.dry_run(
            [RetentionCandidate("old", RetentionArtifactClass.ORIGINAL, "CONFIRMED", self.now - timedelta(days=200))],
            reference_at=self.now,
        )
        actor = UserAccount(
            user_id="retention-user",
            name="Retenção",
            email="retention@example.invalid",
            profile=UserProfile.ADMINISTRADOR,
            password_hash="not-used",
            status=AccountStatus.ATIVA,
            active=True,
            created_at=self.now,
            updated_at=self.now,
        )
        with self.assertRaises(RetentionAuthorizationError):
            service.apply(
                dry_run,
                {"old": RetentionCandidate("old", RetentionArtifactClass.ORIGINAL, "CONFIRMED", self.now - timedelta(days=200), synthetic=True)},
                actor=actor,
                granted_capabilities=frozenset({Capability.MANAGE_RETENTION}),
                allow_synthetic=True,
            )


class StorageRestorePrimitiveTests(unittest.TestCase):
    def test_explicit_restore_is_idempotent_and_integrity_checked(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            evidence = LocalEvidenceStorage(root / "evidence")
            stored = evidence.store(b"conteudo")
            self.assertEqual(evidence.list_references(), (stored.reference,))
            restored = LocalEvidenceStorage(root / "restored")
            restored.restore(stored.reference, b"conteudo", expected_integrity=stored.integrity)
            second = restored.restore(stored.reference, b"conteudo", expected_integrity=stored.integrity)
            self.assertEqual(second.reference, stored.reference)

            artifacts = LocalArtifactStorage(root / "artifacts")
            writer = artifacts.begin("snapshot")
            writer.write(b"snapshot")
            artifact = writer.finalize()
            self.assertEqual(artifacts.list_references(), (artifact.reference,))
            target_artifacts = LocalArtifactStorage(root / "target-artifacts")
            target_artifacts.restore(artifact.reference, b"snapshot", sha256=artifact.sha256, size_bytes=artifact.size_bytes)
            self.assertTrue(target_artifacts.verify(artifact.reference, sha256=artifact.sha256, size_bytes=artifact.size_bytes))


class AcExInventoryTests(unittest.TestCase):
    def test_inventory_is_sanitized_and_does_not_delete(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "backend" / "app").mkdir(parents=True)
            target = root / "backend" / "app" / "academic.py"
            target.write_text("nature = 'ACEX'\n", encoding="utf-8")
            (root / ".git").mkdir()
            (root / ".git" / "hidden.txt").write_text("ACEX", encoding="utf-8")
            inventory = AcExInventoryService().inventory_repository(root, head="synthetic-head", dirty=False)
            self.assertEqual(inventory.status, "INVENTORY_COMPLETE_CANDIDATE")
            self.assertEqual(len(inventory.occurrences), 1)
            self.assertTrue(AcExInventoryService().verify_inventory(root, inventory))
            self.assertTrue(target.exists())


class RecoveryConsistencyCoverageTests(unittest.TestCase):
    def test_duplicate_decision_tables_are_in_consistency_fingerprint(self) -> None:
        self.assertIn("sgi_certificate_duplicate_evidence_snapshots", LocalRecoveryService._CONSISTENCY_TABLES)
        self.assertIn("sgi_certificate_duplicate_assessments", LocalRecoveryService._CONSISTENCY_TABLES)


if __name__ == "__main__":
    unittest.main()
