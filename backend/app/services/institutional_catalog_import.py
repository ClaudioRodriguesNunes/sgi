"""Internal, governed institutional-course import; intentionally has no HTTP API."""
from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable, Literal, Mapping
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend.app.domain.audit import AuditActor, AuditEvent
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository

EXPECTED_COLUMNS = ("IDCURSO", "NOMEDIPLOMA", "MODALIDADE", "LOCALIDADE", "IDLOCALIDADEPRINCIPAL", "GRAU", "GRAU_IDGRAU", "STATUS", "IDTURNO", "TURNO", "DATAVIGENCIA", "DURACAO", "TITULACAO", "RECONHECIMENTO", "ATOADMINISTRATIVO", "DATARECONHECIMENTO", "DATADIARIOOFICIAL", "UNIDADE_IDUNIDADE", "IDORGAO", "DESCRICAO", "SIGLA", "CODIGOEMEC")
INSTITUTIONAL_APPROVAL_BASIS = "CSV_INSTITUTIONAL_PREAPPROVAL"


class InstitutionalCatalogImportError(RuntimeError): pass
class InstitutionalCatalogConflictError(InstitutionalCatalogImportError): pass
class StaleInstitutionalCatalogPlanError(InstitutionalCatalogImportError): pass


@dataclass(frozen=True)
class ExistingCourse:
    course_id: str
    name: str
    code: str
    institutional_id: str | None = None


@dataclass(frozen=True)
class PlannedCourse:
    institutional_id: str
    name: str
    proposed_code: str
    operation: Literal["EQUIVALENT", "ASSOCIATE", "CREATE", "CONFLICT", "REJECTED"]
    source_rows: tuple[int, ...]
    source_offers: tuple[dict[str, str], ...]
    reason: str | None = None
    existing_course_id: str | None = None


def _clean(value: str | None) -> str: return " ".join((value or "").split())
def _code_for(value: str) -> str:
    candidate = f"UFF-{value}".upper()
    return candidate if len(candidate) <= 40 else f"UFF-{hashlib.sha256(value.encode()).hexdigest()[:32]}"
def _course_id_for(value: str) -> str: return f"institutional-course-{hashlib.sha256(value.encode()).hexdigest()[:24]}"
def _json(value: object) -> str: return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
def manifest_digest(manifest: Mapping[str, object]) -> str: return hashlib.sha256(_json(manifest).encode()).hexdigest()


def plan_digest(plan: Mapping[str, object]) -> str:
    """Digest the plan without recursively hashing its digest field."""
    return manifest_digest({key: value for key, value in plan.items() if key != "manifest_sha256"})


def _source(path: Path) -> tuple[str, dict[str, list[tuple[int, dict[str, str]]]], list[PlannedCourse]]:
    raw = path.read_bytes(); checksum = hashlib.sha256(raw).hexdigest()
    try: reader = csv.DictReader(raw.decode("utf-8-sig").splitlines())
    except UnicodeDecodeError as exc: raise ValueError("A fonte institucional deve estar em UTF-8.") from exc
    if tuple(reader.fieldnames or ()) != EXPECTED_COLUMNS: raise ValueError("Cabeçalho institucional incompatível com as 22 colunas autorizadas.")
    grouped: dict[str, list[tuple[int, dict[str, str]]]] = defaultdict(list); rejected: list[PlannedCourse] = []
    for line, row in enumerate(reader, 2):
        item = {key: _clean(value) for key, value in row.items() if key is not None}; iid, name = item["IDCURSO"], item["NOMEDIPLOMA"]
        if not iid or not name: rejected.append(PlannedCourse(iid or f"line-{line}", "", "", "REJECTED", (line,), (item,), "IDCURSO ou NOMEDIPLOMA ausente."))
        elif item["STATUS"].casefold() != "ativo": rejected.append(PlannedCourse(iid, name, "", "REJECTED", (line,), (item,), "STATUS institucional não é Ativo."))
        else: grouped[iid].append((line, item))
    return checksum, grouped, rejected


def plan_institutional_catalog(csv_path: Path, existing_courses: Iterable[ExistingCourse], *, explicit_associations: Mapping[str, str] | None = None) -> dict[str, object]:
    """Side-effect-free manifest. Names are never an automatic identity key."""
    checksum, grouped, rejected = _source(csv_path); courses = tuple(existing_courses); associations = dict(explicit_associations or {})
    unknown_associations = set(associations) - set(grouped)
    if unknown_associations:
        raise ValueError("Reconciliação explícita contém IDCURSO ausente da fonte.")
    by_iid = {c.institutional_id: c for c in courses if c.institutional_id}; by_id = {c.course_id: c for c in courses}; by_code = {c.code.casefold(): c for c in courses}; plans: list[PlannedCourse] = []
    for iid, entries in sorted(grouped.items()):
        rows, offers = tuple(x[0] for x in entries), tuple(x[1] for x in entries); names, degrees = {x["NOMEDIPLOMA"] for x in offers}, {x["GRAU"] for x in offers}; code = _code_for(iid)
        if len(names) != 1 or len(degrees) != 1: plans.append(PlannedCourse(iid, "", code, "CONFLICT", rows, offers, "Identidade possui NOMEDIPLOMA ou GRAU conflitante na própria fonte.")); continue
        name, mapped, requested = next(iter(names)), by_iid.get(iid), associations.get(iid)
        if mapped:
            plans.append(PlannedCourse(iid, name, code, "CONFLICT" if requested and requested != mapped.course_id else "EQUIVALENT", rows, offers, "Reconciliação explícita diverge da associação institucional existente." if requested and requested != mapped.course_id else None, mapped.course_id))
        elif requested:
            existing = by_id.get(requested)
            if existing is None: plans.append(PlannedCourse(iid, name, code, "CONFLICT", rows, offers, "Reconciliação explícita referencia curso inexistente.", requested))
            elif existing.institutional_id: plans.append(PlannedCourse(iid, name, code, "CONFLICT", rows, offers, "Curso indicado já possui outra identidade institucional.", requested))
            else: plans.append(PlannedCourse(iid, name, code, "ASSOCIATE", rows, offers, "Associação explícita; dados do curso serão preservados.", requested))
        elif code.casefold() in by_code: plans.append(PlannedCourse(iid, name, code, "CONFLICT", rows, offers, "Código SGI já pertence a curso sem associação institucional comprovada.", by_code[code.casefold()].course_id))
        else: plans.append(PlannedCourse(iid, name, code, "CREATE", rows, offers))
    plans.extend(rejected); plans.sort(key=lambda x: (x.institutional_id, x.source_rows)); counts = Counter(x.operation for x in plans)
    return {"schema_version": 2, "source": {"path": str(csv_path).replace("\\", "/"), "sha256": checksum, "records": sum(map(len, grouped.values())) + len(rejected)}, "identity": "one_sgi_course_per_IDCURSO", "approval": "institutional_preapproved_without_sgi_user_approval", "explicit_associations": dict(sorted(associations.items())), "safety": {"simulation": True, "creates_subordinate_structures": False, "creates_delegations": False, "overwrites_existing_courses": False}, "summary": {key.lower(): counts[key] for key in ("EQUIVALENT", "ASSOCIATE", "CREATE", "CONFLICT", "REJECTED")}, "courses": [asdict(x) for x in plans]}


class InstitutionalCatalogImporter:
    """Internal PostgreSQL runner; execute accepts only its own fresh simulation."""
    def __init__(self, dsn: str) -> None: self._dsn, self._audit = dsn, PostgresAuditEventRepository(dsn)

    def simulate(self, csv_path: Path, *, explicit_associations: Mapping[str, str] | None = None) -> dict[str, object]:
        with psycopg.connect(self._dsn, row_factory=dict_row) as conn:
            conn.execute("SET TRANSACTION READ ONLY"); existing = self._existing(conn); plan = plan_institutional_catalog(csv_path, existing, explicit_associations=explicit_associations)
        plan["persistent_state_sha256"] = self._state_digest(existing); plan["manifest_sha256"] = plan_digest(plan); return plan

    def destination_identity(self) -> dict[str, str]:
        """Read non-secret, persistent identifiers for the connected destination."""
        with psycopg.connect(self._dsn, row_factory=dict_row) as conn:
            return self._destination_identity(conn)

    def rebind_destination_identity(self, *, authorization_reference: str) -> dict[str, str]:
        """Rotate the local marker after a restore, clone, or recreation."""
        if not isinstance(authorization_reference, str) or not authorization_reference.strip():
            raise InstitutionalCatalogImportError("A nova identidade do destino exige referência explícita de autorização.")
        with psycopg.connect(self._dsn, row_factory=dict_row) as conn:
            try:
                conn.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                conn.execute("UPDATE sgi_institutional_catalog_destination_identity SET destination_id=%s WHERE singleton", (str(uuid4()),))
                identity = self._destination_identity(conn)
                conn.commit()
                return identity
            except Exception:
                conn.rollback()
                raise

    def execute(self, csv_path: Path, plan: Mapping[str, object], *, authorization_reference: str, destination_identity: Mapping[str, str], approved_manifest_sha256: str) -> dict[str, object]:
        if not isinstance(authorization_reference, str) or not authorization_reference.strip(): raise InstitutionalCatalogImportError("A execução exige referência explícita de autorização.")
        expected = str(plan.get("manifest_sha256", "")); associations = plan.get("explicit_associations", {})
        if len(expected) != 64 or not isinstance(associations, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in associations.items()): raise InstitutionalCatalogImportError("A execução exige manifesto simulado e reconciliações válidas.")
        if len(approved_manifest_sha256) != 64:
            raise InstitutionalCatalogImportError("A execução exige o digest aprovado externamente do manifesto.")
        with psycopg.connect(self._dsn, row_factory=dict_row) as conn:
            try:
                conn.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
                if self._destination_identity(conn) != dict(destination_identity):
                    raise InstitutionalCatalogImportError("A identidade persistente do destino diverge do manifesto; simule novamente.")
                conn.execute("LOCK TABLE sgi_courses, sgi_institutional_course_identities IN SHARE ROW EXCLUSIVE MODE")
                existing = self._existing(conn); current = plan_institutional_catalog(csv_path, existing, explicit_associations=associations); current["persistent_state_sha256"] = self._state_digest(existing); current["manifest_sha256"] = plan_digest(current)
                if current["manifest_sha256"] != expected: raise StaleInstitutionalCatalogPlanError("O estado persistido ou a fonte mudou após a simulação; simule novamente.")
                if current["summary"]["conflict"] or current["summary"]["rejected"]: raise InstitutionalCatalogConflictError("O plano contém conflitos ou rejeições.")
                run_id = str(uuid4()); conn.execute("INSERT INTO sgi_institutional_catalog_import_runs (import_run_id,source_sha256,manifest_sha256,approved_manifest_sha256,authorization_reference,executed_at,created_count,associated_count) VALUES (%s,%s,%s,%s,%s,NOW(),0,0)", (run_id, current["source"]["sha256"], current["manifest_sha256"], approved_manifest_sha256, authorization_reference.strip()))  # type: ignore[index]
                created = associated = 0
                for item in current["courses"]:
                    if item["operation"] == "CREATE":
                        course_id = _course_id_for(str(item["institutional_id"])); conn.execute("INSERT INTO sgi_courses (course_id,name,code,active,administrative_status,version,created_by,updated_by,created_at,updated_at) VALUES (%s,%s,%s,TRUE,'ACTIVE',1,NULL,NULL,NOW(),NOW())", (course_id, item["name"], item["proposed_code"])); created += 1
                    elif item["operation"] == "ASSOCIATE": course_id = str(item["existing_course_id"]); associated += 1
                    else: continue
                    conn.execute("INSERT INTO sgi_institutional_course_identities (institutional_id,course_id,source_sha256,source_offers,approval_basis,import_run_id,recorded_at) VALUES (%s,%s,%s,%s,%s,%s,NOW())", (item["institutional_id"], course_id, current["source"]["sha256"], Jsonb(item["source_offers"]), INSTITUTIONAL_APPROVAL_BASIS, run_id))  # type: ignore[index]
                    event = AuditEvent(str(uuid4()), AuditActor.system(), datetime.now(UTC), "INSTITUTIONAL_CATALOG_IMPORTED", f"operation={'CREATED' if item['operation'] == 'CREATE' else 'ASSOCIATED'};institutional_id={item['institutional_id']};approval=PREEXISTING", "institutional_course", str(item["institutional_id"]), course_id, "SUCCESS")
                    self._audit.append_event_in_transaction(event, conn)
                conn.execute("UPDATE sgi_institutional_catalog_import_runs SET created_count=%s, associated_count=%s WHERE import_run_id=%s", (created, associated, run_id)); conn.commit()
            except Exception: conn.rollback(); raise
        return {"import_run_id": run_id, "created": created, "associated": associated, "equivalent": int(current["summary"]["equivalent"]), "manifest_sha256": expected, "approved_manifest_sha256": approved_manifest_sha256}

    @staticmethod
    def _destination_identity(conn: psycopg.Connection[dict[str, object]]) -> dict[str, str]:
        try:
            cluster = conn.execute("SELECT system_identifier::text AS value FROM pg_control_system()").fetchone()
            database = conn.execute("SELECT oid::text AS value FROM pg_database WHERE datname = current_database()").fetchone()
            deployment = conn.execute("SELECT destination_id::text AS value FROM sgi_institutional_catalog_destination_identity WHERE singleton").fetchone()
        except psycopg.Error as exc:
            raise InstitutionalCatalogImportError("Não foi possível determinar a identidade confiável do destino; recuse a carga e corrija o ambiente.") from exc
        if not cluster or not database or not deployment:
            raise InstitutionalCatalogImportError("A identidade persistente do destino está ausente; execute nova simulação em ambiente preparado.")
        return {"cluster_system_identifier": str(cluster["value"]), "database_oid": str(database["value"]), "destination_id": str(deployment["value"])}

    @staticmethod
    def _existing(conn: psycopg.Connection[dict[str, object]]) -> list[ExistingCourse]:
        rows = conn.execute("SELECT c.course_id,c.name,c.code,i.institutional_id FROM sgi_courses c LEFT JOIN sgi_institutional_course_identities i ON i.course_id=c.course_id ORDER BY c.course_id").fetchall()
        return [ExistingCourse(str(x["course_id"]), str(x["name"]), str(x["code"]), str(x["institutional_id"]) if x["institutional_id"] is not None else None) for x in rows]
    @staticmethod
    def _state_digest(items: Iterable[ExistingCourse]) -> str: return hashlib.sha256(_json([asdict(x) for x in sorted(items, key=lambda x: x.course_id)]).encode()).hexdigest()
