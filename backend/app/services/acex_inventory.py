from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
import subprocess
from typing import Iterable


ACEX_PATTERN = re.compile(r"\bACEX\b|CurricularRequirementNature\.ACEX|category_nature\s*=\s*['\"]ACEX['\"]", re.IGNORECASE)
INVENTORY_SPECIFICATION = "INV-ACEX-OV2-11-2.2"
EXCLUDED_DIRS = frozenset({".git", ".venv", "node_modules", ".next", "build", "dist", "__pycache__", ".pytest_cache", "var"})
TEXT_SUFFIXES = frozenset({".py", ".sql", ".md", ".txt", ".json", ".toml", ".ts", ".tsx", ".js", ".jsx", ".yml", ".yaml", ".ps1", ".cmd"})
INCLUDED_DIRECTORIES = (
    "backend/app",
    "backend/migrations",
    "backend/tests",
    "frontend",
    "docs/metodo-operacional/missoes/OV2-11",
)
INCLUDED_FILES = (
    "docs/padroes-transversais.md",
    "docs/padroes/fontes-canonicas.md",
    "docs/padroes/arquitetura/modularidade-fronteiras-e-propriedade.md",
    "docs/padroes/dados-e-banco/dados-banco-e-disponibilidade.md",
    "docs/padroes/seguranca/identidade-autenticacao-autorizacao.md",
    "docs/padroes/qualidade-e-testes/verificacao-endurecimento-e-operacao.md",
    "docs/v1/metodo/prompt-mestre-v1-unificada.md",
    "docs/v1/metodo/estrategia-mcp-ferramentas.md",
    "docs/metodo-operacional/rascunho-pos-ov1-10/prompts/especialista-executor.md",
    "docs/v1/user-stories/US-V1-007-aplicar-retencao-por-artefato.md",
    "docs/v1/user-stories/US-V1-008-comprovar-backup-restauracao.md",
    "docs/v1/user-stories/US-V1-036-inventariar-remover-acex.md",
    "scripts/prepare-v1-env.ps1",
    "scripts/preflight-v1.ps1",
    "scripts/start-codex-v1.cmd",
)


class AcExInventoryError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class AcExOccurrence:
    relative_path: str
    line_number: int
    classification: str
    evidence_kind: str


@dataclass(frozen=True, slots=True)
class AcExDatabaseOccurrence:
    table_name: str
    column_name: str
    match_count: int
    classification: str


@dataclass(frozen=True, slots=True)
class AcExInventory:
    root: str
    head: str
    dirty: bool
    target_fingerprint: str
    occurrences: tuple[AcExOccurrence, ...]
    excluded_directories: tuple[str, ...]
    real_data_count: int | None = None
    database_objects: tuple[str, ...] = ()
    database_occurrences: tuple[AcExDatabaseOccurrence, ...] = ()
    specification: str = INVENTORY_SPECIFICATION

    @property
    def status(self) -> str:
        if self.real_data_count is not None and self.real_data_count > 0:
            return "REAL_DATA_FOUND_STOP"
        return "INVENTORY_COMPLETE_CANDIDATE"

    def to_sanitized_dict(self) -> dict[str, object]:
        return {
            "root": self.root,
            "specification": self.specification,
            "head": self.head,
            "dirty": self.dirty,
            "target_fingerprint": self.target_fingerprint,
            "status": self.status,
            "real_data_count": self.real_data_count,
            "database_objects": list(self.database_objects),
            "database_occurrences": [
                {
                    "table_name": item.table_name,
                    "column_name": item.column_name,
                    "match_count": item.match_count,
                    "classification": item.classification,
                }
                for item in self.database_occurrences
            ],
            "excluded_directories": list(self.excluded_directories),
            "occurrences": [
                {
                    "relative_path": item.relative_path,
                    "line_number": item.line_number,
                    "classification": item.classification,
                    "evidence_kind": item.evidence_kind,
                }
                for item in self.occurrences
            ],
        }


class AcExInventoryService:
    """Produces a sanitized, repeatable ACEX inventory and never removes anything."""

    def inventory_repository(self, root: Path, *, head: str | None = None, dirty: bool | None = None) -> AcExInventory:
        resolved_root = root.resolve()
        if not resolved_root.is_dir():
            raise AcExInventoryError("A raiz do inventário não existe.")
        observed_head = head or self._git_value(resolved_root, ("rev-parse", "HEAD"))
        observed_dirty = dirty if dirty is not None else bool(self._git_value(resolved_root, ("status", "--short")))
        occurrences: set[AcExOccurrence] = set()
        for path in sorted(self._iter_text_files(resolved_root)):
            relative = path.relative_to(resolved_root).as_posix()
            content = path.read_bytes()
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError:
                continue
            for line_number, line in enumerate(text.splitlines(), 1):
                if not ACEX_PATTERN.search(line):
                    continue
                occurrences.add(
                    AcExOccurrence(
                        relative_path=relative,
                        line_number=line_number,
                        classification=self._classify_path(relative),
                        evidence_kind=self._evidence_kind(relative),
                    )
                )
        ordered_occurrences = tuple(sorted(occurrences, key=lambda item: (item.relative_path, item.line_number, item.classification, item.evidence_kind)))
        normalized = "\n".join(
            f"TEXT|{item.relative_path}|{item.line_number}|{item.classification}|{item.evidence_kind}"
            for item in ordered_occurrences
        )
        fingerprint = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return AcExInventory(
            root="repository-root",
            head=observed_head,
            dirty=observed_dirty,
            target_fingerprint=fingerprint,
            occurrences=ordered_occurrences,
            excluded_directories=tuple(sorted(EXCLUDED_DIRS)),
            specification=INVENTORY_SPECIFICATION,
        )

    def inventory_database(self, connection, inventory: AcExInventory) -> AcExInventory:
        columns = connection.execute(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND column_name IN ('nature', 'category_nature')
            ORDER BY table_name, column_name
            """
        ).fetchall()
        object_names = tuple(f"{row[0]}.{row[1]}" for row in columns)
        count = 0
        database_occurrences: list[AcExDatabaseOccurrence] = []
        for table_name, column_name in columns:
            identifier_table = self._safe_identifier(str(table_name))
            identifier_column = self._safe_identifier(str(column_name))
            row = connection.execute(
                f"SELECT COUNT(*) FROM \"{identifier_table}\" WHERE \"{identifier_column}\" = %s",
                ("ACEX",),
            ).fetchone()
            match_count = int(row[0])
            classification = self._database_classification(str(table_name))
            database_occurrences.append(
                AcExDatabaseOccurrence(
                    table_name=str(table_name),
                    column_name=str(column_name),
                    match_count=match_count,
                    classification=classification,
                )
            )
            if classification == "PERSISTED_DATA_CANDIDATE":
                count += match_count
        return AcExInventory(
            root=inventory.root,
            head=inventory.head,
            dirty=inventory.dirty,
            target_fingerprint=inventory.target_fingerprint,
            occurrences=inventory.occurrences,
            excluded_directories=inventory.excluded_directories,
            real_data_count=count,
            database_objects=object_names,
            database_occurrences=tuple(database_occurrences),
            specification=inventory.specification,
        )

    def verify_database_inventory(self, connection, inventory: AcExInventory) -> bool:
        repeated = self.inventory_database(connection, inventory)
        return (
            repeated.real_data_count == inventory.real_data_count
            and repeated.database_occurrences == inventory.database_occurrences
        )

    def verify_inventory(self, root: Path, inventory: AcExInventory) -> bool:
        """Repeat the repository scan and compare only sanitized inventory facts."""
        repeated = self.inventory_repository(root, head=inventory.head, dirty=inventory.dirty)
        return (
            repeated.specification == inventory.specification
            and repeated.target_fingerprint == inventory.target_fingerprint
            and repeated.occurrences == inventory.occurrences
            and repeated.excluded_directories == inventory.excluded_directories
        )

    @staticmethod
    def require_removal_authorization(inventory: AcExInventory, *, gate_b_approved: bool, academic_authorized: bool, institutional_authorized: bool) -> None:
        if inventory.real_data_count and inventory.real_data_count > 0:
            if not academic_authorized or not institutional_authorized:
                raise AcExInventoryError("Dados ACEX reais exigem autorização acadêmica e institucional.")
        if not gate_b_approved:
            raise AcExInventoryError("Gate B é obrigatório antes de remover suporte ACEX.")

    def _iter_text_files(self, root: Path) -> Iterable[Path]:
        candidates: set[Path] = set()
        for relative_directory in INCLUDED_DIRECTORIES:
            directory_root = root / relative_directory
            if not directory_root.is_dir():
                continue
            for directory, directories, filenames in os.walk(directory_root):
                directories[:] = sorted(name for name in directories if name not in EXCLUDED_DIRS)
                for filename in sorted(filenames):
                    path = Path(directory) / filename
                    if path.suffix.lower() in TEXT_SUFFIXES:
                        candidates.add(path)
        for relative_file in INCLUDED_FILES:
            path = root / relative_file
            if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES:
                candidates.add(path)
        yield from sorted(candidates)

    @staticmethod
    def _classify_path(relative: str) -> str:
        if relative.startswith("docs/"):
            return "DOCUMENTATION_HISTORICAL_OR_GOVERNANCE"
        if relative.startswith(("backend/migrations/", "backend/app/", "frontend/app/")):
            return "EXECUTABLE_SUPPORT"
        if relative.startswith(("backend/tests/", "frontend/")):
            return "TEST_OR_FIXTURE"
        return "CONFIGURATION_OR_REFERENCE"

    @staticmethod
    def _evidence_kind(relative: str) -> str:
        if relative.startswith("backend/migrations/"):
            return "SCHEMA_MIGRATION"
        if relative.startswith("backend/tests/") or relative.startswith("frontend/"):
            return "TEST_FIXTURE_OR_CLIENT"
        if relative.startswith("docs/"):
            return "DOCUMENTATION"
        return "SOURCE_OR_CONFIGURATION"

    @staticmethod
    def _database_classification(table_name: str) -> str:
        if table_name in {
            "sgi_activity_categories",
            "sgi_curricular_requirements",
            "sgi_curricular_rules",
        }:
            return "SCHEMA_OR_REFERENCE_CANDIDATE"
        return "PERSISTED_DATA_CANDIDATE"

    @staticmethod
    def _safe_identifier(value: str) -> str:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
            raise AcExInventoryError("Identificador de schema inválido.")
        return value

    @staticmethod
    def _git_value(root: Path, args: tuple[str, ...]) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            raise AcExInventoryError("Não foi possível obter o estado Git do alvo.")
        return result.stdout.strip()
