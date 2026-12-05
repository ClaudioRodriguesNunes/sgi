from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Protocol


class ArtifactStorageError(RuntimeError):
    """Raised when an opaque report artifact cannot be stored or read safely."""


class ArtifactNotFoundError(ArtifactStorageError):
    pass


class ArtifactIntegrityError(ArtifactStorageError):
    pass


@dataclass(frozen=True, slots=True)
class StoredArtifact:
    reference: str
    sha256: str
    size_bytes: int


class ArtifactWriter(Protocol):
    def write(self, chunk: bytes) -> None: ...

    def finalize(self) -> StoredArtifact: ...

    def abort(self) -> None: ...


class ArtifactStorage(Protocol):
    def begin(self, namespace: str) -> ArtifactWriter: ...

    def iter_bytes(self, reference: str, *, chunk_size: int = 64 * 1024) -> Iterable[bytes]: ...

    def verify(self, reference: str, *, sha256: str, size_bytes: int) -> bool: ...

    def delete(self, reference: str) -> bool: ...

    def list_temporary(self, *, older_than_seconds: int) -> tuple[str, ...]: ...

    def delete_temporary(self, reference: str) -> bool: ...

    def list_objects(self, namespace: str, *, older_than_seconds: int) -> tuple[str, ...]: ...
