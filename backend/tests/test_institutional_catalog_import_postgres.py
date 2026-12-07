from pathlib import Path
import tempfile
import unittest

import psycopg

from backend.app.services.institutional_catalog_import import (
    InstitutionalCatalogConflictError,
    InstitutionalCatalogImporter,
    InstitutionalCatalogImportError,
    StaleInstitutionalCatalogPlanError,
)
from backend.tests.migration_support import apply_migrations
from backend.tests.postgres_support import PostgresTestCluster, PostgresTestSupportError


SOURCE = Path(__file__).parent / "fixtures" / "institutional_catalog_courses.csv"
INACTIVE_ROW = "103,Curso Inativo,Presencial,Niterói,4,Bacharelado,4,Inativo,4,Noite,01/01/2025,8,Bacharel,Reconhecido,Ato Sintético,01/01/2025,01/01/2025,4,4,Registro rejeitado,CI,1004\n"


class InstitutionalCatalogImportPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = PostgresTestCluster.start()
        apply_migrations(cls.cluster.dsn)

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.cluster.stop()
        except PostgresTestSupportError as exc:
            if exc.classification != "DIRECTORY_OR_ACL":
                raise

    def setUp(self) -> None:
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute("DELETE FROM sgi_institutional_course_identities")
            connection.execute("DELETE FROM sgi_institutional_catalog_import_runs")
            connection.execute("DELETE FROM sgi_courses WHERE course_id LIKE 'institutional-course-%'")
            connection.execute("DELETE FROM sgi_courses WHERE course_id = 'manual-course'")
            connection.commit()
        self.importer = InstitutionalCatalogImporter(self.cluster.dsn)

    def _execute(self, source: Path, plan: dict[str, object], authorization_reference: str) -> dict[str, object]:
        return self.importer.execute(
            source,
            plan,
            authorization_reference=authorization_reference,
            destination_identity=self.importer.destination_identity(),
            approved_manifest_sha256="a" * 64,
        )

    def test_empty_snapshot_load_is_audited_active_and_idempotent(self) -> None:
        plan = self.importer.simulate(SOURCE)
        self.assertEqual(plan["summary"]["create"], 3)
        with psycopg.connect(self.cluster.dsn) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sgi_institutional_course_identities").fetchone()[0], 0)
        first = self._execute(SOURCE, plan, "CAT-PED/P02-C03 isolated test")
        self.assertEqual(first["created"], 3)
        with psycopg.connect(self.cluster.dsn) as connection:
            identities = connection.execute("SELECT COUNT(*) FROM sgi_institutional_course_identities").fetchone()[0]
            approved = connection.execute("SELECT COUNT(*) FROM sgi_institutional_course_identities i JOIN sgi_courses c ON c.course_id=i.course_id WHERE c.active AND c.administrative_status='ACTIVE' AND c.created_by IS NULL AND c.updated_by IS NULL").fetchone()[0]
            grades = connection.execute("SELECT COUNT(*) FROM sgi_curriculum_grades g JOIN sgi_institutional_course_identities i ON i.course_id=g.course_id").fetchone()[0]
            delegations = connection.execute("SELECT COUNT(*) FROM sgi_validator_courses v JOIN sgi_institutional_course_identities i ON i.course_id=v.course_id").fetchone()[0]
            audit = connection.execute("SELECT COUNT(*) FROM sgi_audit_events WHERE action_type='INSTITUTIONAL_CATALOG_IMPORTED'").fetchone()[0]
        self.assertEqual((identities, approved, grades, delegations, audit), (3, 3, 0, 0, 3))
        second = self._execute(SOURCE, self.importer.simulate(SOURCE), "CAT-PED/P02-C03 isolated idempotency")
        self.assertEqual((second["created"], second["associated"], second["equivalent"]), (0, 0, 3))

    def test_stale_plan_is_rejected_without_partial_mutation(self) -> None:
        plan = self.importer.simulate(SOURCE)
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute("INSERT INTO sgi_courses (course_id,name,code,active,administrative_status,version,created_at,updated_at) VALUES ('intervening-course','Intervening','INTERVENING',TRUE,'ACTIVE',1,NOW(),NOW())")
            connection.commit()
        with self.assertRaises(StaleInstitutionalCatalogPlanError):
            self._execute(SOURCE, plan, "must reject stale")
        with psycopg.connect(self.cluster.dsn) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sgi_institutional_course_identities").fetchone()[0], 0)

    def test_plan_with_rejection_is_refused_without_persistent_mutation(self) -> None:
        header, *eligible_rows = SOURCE.read_text(encoding="utf-8").splitlines()
        with tempfile.TemporaryDirectory() as directory:
            rejected_source = Path(directory) / "catalog-with-inactive-row.csv"
            rejected_source.write_text("\n".join((header, *eligible_rows, INACTIVE_ROW.rstrip("\n"))) + "\n", encoding="utf-8")
            rejected_plan = self.importer.simulate(rejected_source)
            self.assertEqual(rejected_plan["summary"]["rejected"], 1)
            with self.assertRaises(InstitutionalCatalogConflictError):
                self._execute(rejected_source, rejected_plan, "must reject inactive source row")
        with psycopg.connect(self.cluster.dsn) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sgi_institutional_course_identities").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sgi_institutional_catalog_import_runs").fetchone()[0], 0)

    def test_independent_homonymous_destination_is_rejected_before_mutation(self) -> None:
        """A fresh cluster can be logically identical yet must not accept this plan."""
        plan = self.importer.simulate(SOURCE)
        first_identity = self.importer.destination_identity()
        other = PostgresTestCluster.start()
        try:
            apply_migrations(other.dsn)
            other_importer = InstitutionalCatalogImporter(other.dsn)
            self.assertNotEqual(first_identity, other_importer.destination_identity())
            with self.assertRaisesRegex(InstitutionalCatalogImportError, "identidade persistente"):
                other_importer.execute(
                    SOURCE,
                    plan,
                    authorization_reference="must reject homonymous isolated destination",
                    destination_identity=first_identity,
                    approved_manifest_sha256="b" * 64,
                )
            with psycopg.connect(other.dsn) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM sgi_institutional_course_identities").fetchone()[0], 0)
        finally:
            other.stop()

    def test_explicit_association_preserves_manual_course(self) -> None:
        header, row = SOURCE.read_text(encoding="utf-8").splitlines()[:2]
        institutional_id = row.split(",", 1)[0].strip('"')
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "one-course.csv"
            source.write_text(f"{header}\n{row}\n", encoding="utf-8")
            with psycopg.connect(self.cluster.dsn) as connection:
                connection.execute("INSERT INTO sgi_courses (course_id,name,code,active,administrative_status,version,created_at,updated_at) VALUES ('manual-course','Manual preserved','MANUAL-01',TRUE,'ACTIVE',7,NOW(),NOW())")
                connection.commit()
            plan = self.importer.simulate(source, explicit_associations={institutional_id: "manual-course"})
            self.assertEqual(plan["summary"]["associate"], 1)
            result = self._execute(source, plan, "explicit isolated reconciliation")
        self.assertEqual(result["associated"], 1)
        with psycopg.connect(self.cluster.dsn) as connection:
            course = connection.execute("SELECT name,code,version FROM sgi_courses WHERE course_id='manual-course'").fetchone()
            identity = connection.execute("SELECT institutional_id FROM sgi_institutional_course_identities WHERE course_id='manual-course'").fetchone()
        self.assertEqual(course, ("Manual preserved", "MANUAL-01", 7))
        self.assertEqual(identity, (institutional_id,))

    def test_failure_after_write_rolls_back_and_recovers_idempotently(self) -> None:
        """The injected failure is test-only and happens after identity persistence."""
        with psycopg.connect(self.cluster.dsn) as connection:
            connection.execute("INSERT INTO sgi_courses (course_id,name,code,active,administrative_status,version,created_at,updated_at) VALUES ('manual-course','Manual preserved','MANUAL-01',TRUE,'ACTIVE',7,NOW(),NOW())")
            connection.commit()
        with psycopg.connect(self.cluster.dsn) as connection:
            audit_before_failure = connection.execute("SELECT COUNT(*) FROM sgi_audit_events WHERE action_type='INSTITUTIONAL_CATALOG_IMPORTED'").fetchone()[0]
        plan = self.importer.simulate(SOURCE)
        writes_seen: list[int] = []
        original_append = self.importer._audit.append_event_in_transaction

        def fail_after_identity(*args: object, **kwargs: object) -> object:
            connection = args[1]
            row = connection.execute("SELECT COUNT(*) AS identity_count FROM sgi_institutional_course_identities").fetchone()
            writes_seen.append(int(row["identity_count"]))
            raise RuntimeError("deliberate test failure after institutional write")

        self.importer._audit.append_event_in_transaction = fail_after_identity  # type: ignore[method-assign]
        with self.assertRaisesRegex(RuntimeError, "deliberate test failure"):
            self._execute(SOURCE, plan, "rollback proof isolated test")
        self.importer._audit.append_event_in_transaction = original_append
        self.assertGreater(writes_seen[0], 0)
        with psycopg.connect(self.cluster.dsn) as independent:
            self.assertEqual(independent.execute("SELECT COUNT(*) FROM sgi_institutional_course_identities").fetchone()[0], 0)
            self.assertEqual(independent.execute("SELECT COUNT(*) FROM sgi_institutional_catalog_import_runs").fetchone()[0], 0)
            self.assertEqual(independent.execute("SELECT COUNT(*) FROM sgi_audit_events WHERE action_type='INSTITUTIONAL_CATALOG_IMPORTED'").fetchone()[0], audit_before_failure)
            self.assertEqual(independent.execute("SELECT name,code,version FROM sgi_courses WHERE course_id='manual-course'").fetchone(), ("Manual preserved", "MANUAL-01", 7))
        recovered = self._execute(SOURCE, self.importer.simulate(SOURCE), "recovery isolated test")
        self.assertEqual(recovered["created"], 3)
        rerun = self._execute(SOURCE, self.importer.simulate(SOURCE), "recovery idempotency isolated test")
        self.assertEqual((rerun["created"], rerun["associated"], rerun["equivalent"]), (0, 0, 3))


if __name__ == "__main__":
    unittest.main()
