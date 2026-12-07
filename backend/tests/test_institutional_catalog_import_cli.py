from __future__ import annotations

import json
import hashlib
import sys
from pathlib import Path
from unittest.mock import patch

from backend.scripts import institutional_catalog_import as cli


SOURCE = Path(__file__).parent / "fixtures" / "institutional_catalog_courses.csv"
SOURCE_SHA256 = hashlib.sha256(SOURCE.read_bytes()).hexdigest()


class FakeImporter:
    execute_calls: list[tuple[Path, dict[str, object], str]] = []

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def simulate(self, source: Path, *, explicit_associations: dict[str, str] | None = None) -> dict[str, object]:
        return {
            "manifest_sha256": "a" * 64,
            "explicit_associations": explicit_associations or {},
            "summary": {"create": 3, "associate": 0, "equivalent": 0, "conflict": 0, "rejected": 0},
        }

    def destination_identity(self) -> dict[str, str]:
        return {"cluster_system_identifier": "cluster-a", "database_oid": "123", "destination_id": "identity-a"}

    def execute(self, source: Path, plan: dict[str, object], *, authorization_reference: str, destination_identity: dict[str, str], approved_manifest_sha256: str) -> dict[str, object]:
        self.execute_calls.append((source, plan, authorization_reference))
        return {"created": 3, "associated": 0, "equivalent": 0, "manifest_sha256": plan["manifest_sha256"], "approved_manifest_sha256": approved_manifest_sha256}


def _invoke(arguments: list[str], dsn: str = "postgresql://operator@127.0.0.1:5432/sgi_test_catalog") -> int:
    with patch.object(sys, "argv", ["institutional_catalog_import.py", *arguments]), patch.dict("os.environ", {"SGI_DATABASE_URL": dsn}, clear=True), patch.object(cli, "InstitutionalCatalogImporter", FakeImporter), patch.object(cli, "EXPECTED_SOURCE_SHA256", SOURCE_SHA256):
        return cli.main()


def test_simulation_writes_secret_free_target_bound_manifest(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    assert _invoke(["--source", str(SOURCE), "simulate", "--manifest-out", str(manifest)]) == 0
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert payload["target"] == {"host": "127.0.0.1", "port": 5432, "database": "sgi_test_catalog", "user": "operator"}
    assert "postgresql://" not in manifest.read_text(encoding="utf-8")
    assert payload["destination_identity"]["destination_id"] == "identity-a"
    assert payload["plan"]["summary"]["create"] == 3
    assert _invoke(["--source", str(SOURCE), "inspect", "--manifest", str(manifest)]) == 0


def test_execution_requires_matching_target_manifest_and_authorization(tmp_path: Path) -> None:
    FakeImporter.execute_calls.clear()
    manifest = tmp_path / "manifest.json"
    assert _invoke(["--source", str(SOURCE), "simulate", "--manifest-out", str(manifest)]) == 0
    digest = json.loads(manifest.read_text(encoding="utf-8"))["manifest_sha256"]
    command = ["--source", str(SOURCE), "execute", "--manifest", str(manifest), "--authorization-reference", "AUTH-CAT-PED-P06-001", "--approved-manifest-digest", digest]
    assert _invoke(command) == 0
    assert FakeImporter.execute_calls[0][2] == "AUTH-CAT-PED-P06-001"
    assert _invoke(command, "postgresql://operator@127.0.0.1:5432/other_database") == 20


def test_execution_refuses_tampered_manifest_even_when_internal_plan_hash_is_unchanged(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.json"
    assert _invoke(["--source", str(SOURCE), "simulate", "--manifest-out", str(manifest)]) == 0
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["plan"]["summary"]["create"] = 999
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    assert _invoke(["--source", str(SOURCE), "execute", "--manifest", str(manifest), "--authorization-reference", "AUTH-CAT-PED-P06-002", "--approved-manifest-digest", payload["manifest_sha256"]]) == 20
