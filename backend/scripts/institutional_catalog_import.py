"""Governed operator interface for the institutional catalog importer.

The command is deliberately simulation-first.  It receives the database URL
only from the process environment and never serializes it in its manifest or
output.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.services.institutional_catalog_import import (  # noqa: E402
    InstitutionalCatalogImporter,
    InstitutionalCatalogImportError,
)


DEFAULT_SOURCE = PROJECT_ROOT / "docs" / "cursos-grad-2-2025.csv"
EXPECTED_SOURCE_SHA256 = "44454cacb089aa8698505d3f64ead94e834fd54e2e192a920845e1601dbc9ddb"
MANIFEST_VERSION = 2


def _target(dsn: str) -> dict[str, object]:
    parsed = urlsplit(dsn)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname or not parsed.path.strip("/"):
        raise ValueError("SGI_DATABASE_URL deve identificar um alvo PostgreSQL válido.")
    return {
        "host": parsed.hostname,
        "port": parsed.port or 5432,
        "database": unquote(parsed.path.lstrip("/")),
        "user": unquote(parsed.username or ""),
    }


def _read_associations(path: Path | None) -> dict[str, str]:
    if path is None:
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not all(isinstance(key, str) and isinstance(value, str) for key, value in payload.items()):
        raise ValueError("O mapa de associações deve ser um objeto JSON IDCURSO -> course_id.")
    return dict(sorted(payload.items()))


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def _manifest_digest(payload: dict[str, object]) -> str:
    protected = {key: payload[key] for key in ("schema_version", "target", "destination_identity", "source_sha256", "plan") if key in payload}
    return hashlib.sha256(json.dumps(protected, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _load_manifest(path: Path, target: dict[str, object], destination_identity: dict[str, str], approved_digest: str) -> tuple[dict[str, object], str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("schema_version") != MANIFEST_VERSION:
        raise ValueError("Manifesto institucional incompatível; realize nova simulação.")
    if payload.get("target") != target:
        raise ValueError("Manifesto pertence a outro alvo; simule novamente no banco identificado.")
    if payload.get("destination_identity") != destination_identity:
        raise ValueError("Manifesto pertence a outra identidade persistente de destino; simule novamente.")
    plan = payload.get("plan")
    actual_digest = _manifest_digest(payload)
    if not isinstance(plan, dict) or payload.get("manifest_sha256") != actual_digest:
        raise ValueError("Manifesto institucional inválido ou incompatível.")
    if approved_digest.lower() != actual_digest:
        raise ValueError("Digest aprovado diverge do manifesto apresentado; recuse a carga e obtenha nova autorização.")
    return plan, actual_digest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SGI institutional catalog importer (simulation-first).")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="CSV institucional autorizado (default: docs/cursos-grad-2-2025.csv)")
    parser.add_argument("--associations", type=Path, help="JSON explícito IDCURSO -> course_id; nunca há associação por nome")
    subcommands = parser.add_subparsers(dest="command", required=True)
    simulate = subcommands.add_parser("simulate", help="gera manifesto sem mutar o banco")
    simulate.add_argument("--manifest-out", required=True, type=Path)
    inspect = subcommands.add_parser("inspect", help="recalcula e confere o digest canônico sem mutar o banco")
    inspect.add_argument("--manifest", required=True, type=Path)
    execute = subcommands.add_parser("execute", help="executa somente manifesto autorizado")
    execute.add_argument("--manifest", required=True, type=Path)
    execute.add_argument("--authorization-reference", required=True)
    execute.add_argument("--approved-manifest-digest", required=True, help="SHA-256 do manifesto efetivamente aprovado pelo operador")
    rebind = subcommands.add_parser("rebind-destination", help="rotaciona a identidade após restauração, clonagem ou recriação")
    rebind.add_argument("--authorization-reference", required=True)
    rebind.add_argument("--confirm-recreated-destination", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        dsn = os.environ.get("SGI_DATABASE_URL", "")
        if not dsn:
            raise ValueError("SGI_DATABASE_URL ausente; use o preparador canônico com credencial mascarada.")
        target = _target(dsn)
        source = args.source.resolve()
        if source != DEFAULT_SOURCE.resolve():
            raise ValueError("Esta interface aceita somente docs/cursos-grad-2-2025.csv nesta missão.")
        if hashlib.sha256(source.read_bytes()).hexdigest() != EXPECTED_SOURCE_SHA256:
            raise ValueError("SHA-256 da fonte institucional não confere com o CSV autorizado.")
        importer = InstitutionalCatalogImporter(dsn)
        destination_identity = importer.destination_identity()
        if args.command == "rebind-destination":
            if not args.confirm_recreated_destination:
                raise ValueError("Confirme a recriação do destino antes de rotacionar sua identidade.")
            identity = importer.rebind_destination_identity(authorization_reference=args.authorization_reference)
            print(json.dumps({"status": "DESTINATION_REBOUND", "target": target, "destination_identity": identity}, ensure_ascii=False, sort_keys=True))
            return 0
        if args.command == "inspect":
            payload = json.loads(args.manifest.resolve().read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("Manifesto institucional inválido ou incompatível.")
            _load_manifest(args.manifest.resolve(), target, destination_identity, str(payload.get("manifest_sha256", "")))
            print(json.dumps({"status": "INSPECTED", "target": target, "destination_identity": destination_identity, "manifest": str(args.manifest), "manifest_sha256": payload["manifest_sha256"]}, ensure_ascii=False, sort_keys=True))
            return 0
        if args.command == "simulate":
            plan = importer.simulate(source, explicit_associations=_read_associations(args.associations))
            payload: dict[str, Any] = {
                "schema_version": MANIFEST_VERSION,
                "target": target,
                "destination_identity": destination_identity,
                "source_sha256": EXPECTED_SOURCE_SHA256,
                "plan": plan,
            }
            payload["manifest_sha256"] = _manifest_digest(payload)
            _write_json(args.manifest_out.resolve(), payload)
            print(json.dumps({"status": "SIMULATED", "target": target, "destination_identity": destination_identity, "manifest": str(args.manifest_out), "manifest_sha256": payload["manifest_sha256"], "summary": plan["summary"]}, ensure_ascii=False, sort_keys=True))
            return 0
        plan, approved_digest = _load_manifest(args.manifest.resolve(), target, destination_identity, args.approved_manifest_digest)
        result = importer.execute(source, plan, authorization_reference=args.authorization_reference, destination_identity=destination_identity, approved_manifest_sha256=approved_digest)
        verification = importer.simulate(source, explicit_associations=plan["explicit_associations"])
        print(json.dumps({"status": "EXECUTED", "target": target, "result": result, "post_load_summary": verification["summary"]}, ensure_ascii=False, sort_keys=True))
        return 0
    except (OSError, ValueError, json.JSONDecodeError, InstitutionalCatalogImportError) as exc:
        print(json.dumps({"status": "REFUSED", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 20


if __name__ == "__main__":
    raise SystemExit(main())
