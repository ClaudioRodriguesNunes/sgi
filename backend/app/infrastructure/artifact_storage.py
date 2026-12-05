from __future__ import annotations

import hashlib
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from backend.app.services.artifact_storage import (
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactStorageError,
    StoredArtifact,
)


_NAMESPACES = {"snapshot", "export"}
_REFERENCE = re.compile(r"art1_(snapshot|export)_([0-9a-f]{32})")


class LocalArtifactWriter:
    def __init__(self, root: Path, namespace: str) -> None:
        if namespace not in _NAMESPACES:
            raise ArtifactStorageError("Namespace de artefato inválido.")
        self._root = root
        self._namespace = namespace
        self._token = uuid4().hex
        self._reference = f"art1_{namespace}_{self._token}"
        self._temporary = self._confined(root / "temporary" / namespace / f"{self._token}.part")
        self._target = self._confined(root / "objects" / namespace / self._token[:2] / f"{self._token}.bin")
        self._temporary.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._stream = self._temporary.open("xb")
        except OSError as exc:
            raise ArtifactStorageError("Temporário do artefato não pôde ser criado.") from exc
        self._digest = hashlib.sha256()
        self._size = 0
        self._closed = False

    def write(self, chunk: bytes) -> None:
        if self._closed:
            raise ArtifactStorageError("Writer de artefato já finalizado.")
        if not isinstance(chunk, bytes):
            raise TypeError("Artifact chunks must be bytes.")
        try:
            self._stream.write(chunk)
        except OSError as exc:
            self.abort()
            raise ArtifactStorageError("Artefato não pôde ser escrito.") from exc
        self._digest.update(chunk)
        self._size += len(chunk)

    def finalize(self) -> StoredArtifact:
        if self._closed:
            raise ArtifactStorageError("Writer de artefato já finalizado.")
        self._closed = True
        try:
            self._stream.flush()
            os.fsync(self._stream.fileno())
            self._stream.close()
            self._target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(self._temporary, self._target)
        except OSError as exc:
            self.abort()
            raise ArtifactStorageError("Artefato não pôde ser finalizado.") from exc
        return StoredArtifact(
            reference=self._reference,
            sha256=self._digest.hexdigest(),
            size_bytes=self._size,
        )

    def abort(self) -> None:
        if not self._stream.closed:
            self._stream.close()
        self._closed = True
        try:
            self._temporary.unlink(missing_ok=True)
        except OSError:
            pass

    def _confined(self, candidate: Path) -> Path:
        resolved = candidate.resolve()
        try:
            resolved.relative_to(self._root)
        except ValueError as exc:
            raise ArtifactStorageError("Caminho de artefato inválido.") from exc
        return resolved


class LocalArtifactStorage:
    """Local replaceable adapter with opaque references and separate namespaces."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def begin(self, namespace: str) -> LocalArtifactWriter:
        return LocalArtifactWriter(self._root, namespace)

    def iter_bytes(self, reference: str, *, chunk_size: int = 64 * 1024):
        path = self._path(reference)
        try:
            with path.open("rb") as stream:
                while chunk := stream.read(chunk_size):
                    yield chunk
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError("Artefato não encontrado.") from exc
        except OSError as exc:
            raise ArtifactStorageError("Artefato não pôde ser lido.") from exc

    def verify(self, reference: str, *, sha256: str, size_bytes: int) -> bool:
        digest = hashlib.sha256()
        observed_size = 0
        try:
            for chunk in self.iter_bytes(reference):
                digest.update(chunk)
                observed_size += len(chunk)
        except ArtifactNotFoundError:
            return False
        if observed_size != size_bytes or digest.hexdigest() != sha256:
            raise ArtifactIntegrityError("Integridade do artefato não confirmada.")
        return True

    def list_references(self) -> tuple[str, ...]:
        """List opaque objects in both namespaces for reconciliation."""
        objects_root = self._root / "objects"
        if not objects_root.exists():
            return ()
        references: set[str] = set()
        for namespace in _NAMESPACES:
            for candidate in (objects_root / namespace).rglob("*.bin"):
                token = candidate.stem
                if re.fullmatch(r"[0-9a-f]{32}", token):
                    references.add(f"art1_{namespace}_{token}")
        return tuple(sorted(references))

    def delete(self, reference: str) -> bool:
        path = self._path(reference)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise ArtifactStorageError("Artefato não pôde ser removido.") from exc
        return True

    def restore(self, reference: str, content: bytes, *, sha256: str, size_bytes: int) -> StoredArtifact:
        """Restore one opaque artifact without accepting a physical path."""
        observed_sha256 = hashlib.sha256(content).hexdigest()
        if len(content) != size_bytes or observed_sha256 != sha256:
            raise ArtifactIntegrityError("O artefato restaurado não corresponde ao manifesto.")
        target = self._path(reference)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as restored_file:
                restored_file.write(content)
                restored_file.flush()
        except FileExistsError:
            if not self.verify(reference, sha256=sha256, size_bytes=size_bytes):
                raise ArtifactIntegrityError("O destino existente não corresponde ao manifesto.")
        except OSError as exc:
            raise ArtifactStorageError("O artefato restaurado não pôde ser persistido.") from exc
        return StoredArtifact(reference=reference, sha256=sha256, size_bytes=size_bytes)

    def list_temporary(self, *, older_than_seconds: int) -> tuple[str, ...]:
        cutoff = datetime.now(UTC) - timedelta(seconds=older_than_seconds)
        temporary_root = self._root / "temporary"
        if not temporary_root.exists():
            return ()
        found: list[str] = []
        for candidate in temporary_root.rglob("*.part"):
            modified = datetime.fromtimestamp(candidate.stat().st_mtime, tz=UTC)
            if modified <= cutoff:
                found.append(str(candidate.relative_to(self._root)))
        return tuple(sorted(found))

    def delete_temporary(self, reference: str) -> bool:
        candidate = (self._root / reference).resolve()
        temporary_root = (self._root / "temporary").resolve()
        try:
            candidate.relative_to(temporary_root)
        except ValueError as exc:
            raise ArtifactNotFoundError("Referência temporária inválida.") from exc
        if candidate.suffix != ".part":
            raise ArtifactNotFoundError("Referência temporária inválida.")
        try:
            candidate.unlink()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise ArtifactStorageError("Temporário não pôde ser removido.") from exc
        return True

    def list_objects(self, namespace: str, *, older_than_seconds: int) -> tuple[str, ...]:
        if namespace not in _NAMESPACES:
            raise ArtifactStorageError("Namespace de artefato inválido.")
        cutoff = datetime.now(UTC) - timedelta(seconds=older_than_seconds)
        object_root = self._root / "objects" / namespace
        if not object_root.exists():
            return ()
        found: list[str] = []
        for candidate in object_root.rglob("*.bin"):
            modified = datetime.fromtimestamp(candidate.stat().st_mtime, tz=UTC)
            if modified > cutoff:
                continue
            token = candidate.stem
            if re.fullmatch(r"[0-9a-f]{32}", token):
                found.append(f"art1_{namespace}_{token}")
        return tuple(sorted(found))

    def _path(self, reference: str) -> Path:
        match = _REFERENCE.fullmatch(reference)
        if match is None:
            raise ArtifactNotFoundError("Referência opaca inválida.")
        namespace, token = match.groups()
        resolved = (self._root / "objects" / namespace / token[:2] / f"{token}.bin").resolve()
        try:
            resolved.relative_to(self._root)
        except ValueError as exc:
            raise ArtifactNotFoundError("Referência opaca inválida.") from exc
        return resolved
