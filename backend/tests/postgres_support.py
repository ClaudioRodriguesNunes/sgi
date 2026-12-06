from __future__ import annotations

import errno
import json
import os
import secrets as secure_secrets
import shutil
import socket
import stat
import subprocess
import sys
import time
import unittest
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import psycopg
from psycopg import sql

from backend.app.services.account_reconciliation import (
    IsolatedTargetAuthorization,
    load_isolated_target_authorization,
)


PROJECT_ROOT = Path(__file__).resolve().parents[2]
POSTGRES_ARTIFACTS_ROOT = PROJECT_ROOT / "var" / "test-postgres"
DEFAULT_POSTGRES_BIN_DIR = Path("D:/PostgreSQL/16/bin")
CLEANUP_RETRY_DELAYS_SECONDS = (0.1, 0.25)

PostgresMode = Literal["temporary", "external_url"]


class PostgresTestSupportError(RuntimeError):
    """Base error that keeps the diagnostic location and evidence classification."""

    def __init__(
        self,
        message: str,
        *,
        classification: str,
        execution_dir: Path,
    ) -> None:
        super().__init__(message)
        self.classification = classification
        self.execution_dir = execution_dir


class PostgresBinariesUnavailable(unittest.SkipTest):
    """Raised when temporary-cluster binaries cannot be resolved safely."""

    def __init__(self, message: str, *, execution_dir: Path) -> None:
        super().__init__(message)
        self.classification = "EXECUTABLE_OR_PATH"
        self.execution_dir = execution_dir


@dataclass(frozen=True, slots=True)
class CommandResult:
    phase: str
    command: tuple[str, ...]
    working_directory: str
    resolved_executable: str
    exit_code: int | None
    stdout: str
    stderr: str
    started_at_utc: str
    finished_at_utc: str
    server_log_path: str | None
    timed_out: bool = False


@dataclass(slots=True)
class _DirectPostgresProcess:
    process: subprocess.Popen[bytes]
    stdout_handle: Any
    stderr_handle: Any
    stdout_path: Path


class PostgresCommandError(PostgresTestSupportError):
    """Raised after a PostgreSQL command fails and its output is persisted."""

    def __init__(
        self,
        result: CommandResult,
        *,
        classification: str,
        execution_dir: Path,
    ) -> None:
        exit_description = (
            "sem código de saída" if result.exit_code is None else str(result.exit_code)
        )
        super().__init__(
            (
                f"PostgreSQL command failed during {result.phase} "
                f"(exit code: {exit_description}). Diagnostics preserved at "
                f"{execution_dir}."
            ),
            classification=classification,
            execution_dir=execution_dir,
        )
        self.result = result


@dataclass(slots=True)
class _DiagnosticRecorder:
    path: Path
    secrets: tuple[str, ...] = ()

    def record(self, event: str, **details: Any) -> None:
        payload = {
            "timestamp_utc": _utc_now(),
            "event": event,
            **details,
        }
        sanitized = _sanitize_value(payload, self.secrets)
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(sanitized, ensure_ascii=False, sort_keys=True))
            stream.write("\n")


def redact_database_url(value: str) -> str:
    """Return a stable marker instead of exposing any database URL component."""

    if not value:
        return "<empty PostgreSQL test database URL>"
    return "<redacted PostgreSQL test database URL>"


def _require_isolated_test_database(database_url: str) -> str:
    database_name = urlparse(database_url).path.lstrip("/")
    if not database_name.startswith(("sgi_e2e_", "sgi_test_")):
        raise ValueError(
            "PostgreSQL-backed tests require an isolated sgi_e2e_* or "
            "sgi_test_* database."
        )
    return database_name


def _create_temporary_test_database(admin_dsn: str, database_name: str) -> None:
    with psycopg.connect(admin_dsn, autocommit=True) as connection:
        connection.execute(
            sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name))
        )


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _sanitize_value(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        sanitized = value
        for secret in secrets:
            if secret:
                sanitized = sanitized.replace(secret, "<redacted>")
        return sanitized
    if isinstance(value, dict):
        return {key: _sanitize_value(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_value(item, secrets) for item in value]
    return value


def _database_url_secrets(database_url: str) -> tuple[str, ...]:
    return (database_url,) if database_url else ()


def _new_execution_directory() -> Path:
    root = POSTGRES_ARTIFACTS_ROOT.resolve()
    root.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    execution_dir = root / f"{timestamp}-{os.getpid()}-{os.urandom(4).hex()}"
    execution_dir.mkdir(exist_ok=False)
    return execution_dir


def _filesystem_support_error(
    *,
    operation: str,
    exc: OSError,
    recorder: _DiagnosticRecorder | None,
    execution_dir: Path,
    classification: str = "DIRECTORY_OR_ACL",
) -> PostgresTestSupportError:
    if recorder is not None:
        try:
            recorder.record(
                "filesystem_operation_failed",
                operation=operation,
                classification=classification,
                exception_type=type(exc).__name__,
                errno=getattr(exc, "errno", None),
                winerror=getattr(exc, "winerror", None),
                sensitive_detail_recorded=False,
            )
        except OSError:
            pass
    return PostgresTestSupportError(
        f"PostgreSQL test support could not complete {operation}. "
        f"Diagnostics preserved at {execution_dir}.",
        classification=classification,
        execution_dir=execution_dir,
    )


def _write_temporary_credential(
    path: Path,
    password: str,
    *,
    recorder: _DiagnosticRecorder,
    execution_dir: Path,
) -> None:
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(f"{password}\n")
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as exc:
        if path.exists():
            _scrub_and_remove_temporary_credential(
                path,
                recorder=recorder,
                execution_dir=execution_dir,
            )
        raise _filesystem_support_error(
            operation="write_temporary_credential",
            exc=exc,
            recorder=recorder,
            execution_dir=execution_dir,
        ) from None


def _scrub_and_remove_temporary_credential(
    path: Path,
    *,
    recorder: _DiagnosticRecorder,
    execution_dir: Path,
) -> None:
    if not path.exists():
        recorder.record(
            "temporary_credential_removed",
            file_existed=False,
            credential_value_recorded=False,
        )
        return

    try:
        size = max(path.stat().st_size, 1)
        with path.open("r+b", buffering=0) as stream:
            stream.write(b"\x00" * size)
            stream.flush()
            os.fsync(stream.fileno())
            stream.truncate(0)
            os.fsync(stream.fileno())
    except OSError as exc:
        recorder.record(
            "temporary_credential_scrub_failed",
            classification="DIRECTORY_OR_ACL",
            exception_type=type(exc).__name__,
            errno=getattr(exc, "errno", None),
            winerror=getattr(exc, "winerror", None),
            credential_may_remain=True,
        )
        raise PostgresTestSupportError(
            "Temporary PostgreSQL credential could not be scrubbed. "
            f"Diagnostics preserved at {execution_dir}.",
            classification="DIRECTORY_OR_ACL",
            execution_dir=execution_dir,
        ) from None

    try:
        path.unlink()
    except OSError as exc:
        recorder.record(
            "temporary_credential_remove_failed",
            classification="DIRECTORY_OR_ACL",
            exception_type=type(exc).__name__,
            errno=getattr(exc, "errno", None),
            winerror=getattr(exc, "winerror", None),
            credential_scrubbed=True,
            credential_may_remain=False,
        )
        raise PostgresTestSupportError(
            "Scrubbed PostgreSQL credential file could not be removed. "
            f"Diagnostics preserved at {execution_dir}.",
            classification="DIRECTORY_OR_ACL",
            execution_dir=execution_dir,
        ) from None

    recorder.record(
        "temporary_credential_removed",
        file_existed=True,
        credential_scrubbed=True,
        credential_value_recorded=False,
    )


def _resolve_executable(bin_dir: Path, name: str) -> Path | None:
    candidates = (bin_dir / f"{name}.exe", bin_dir / name)
    return next((candidate.resolve() for candidate in candidates if candidate.is_file()), None)


def _postgres_direct_command(
    bin_dir: Path,
    data_dir: Path,
    port: int,
    socket_dir: Path,
) -> list[str]:
    executable = _resolve_executable(bin_dir, "postgres")
    if executable is None:
        raise PostgresBinariesUnavailable(
            "postgres.exe was not found for direct temporary-cluster startup.",
            execution_dir=data_dir.parent,
        )
    return [
        str(executable),
        "-D",
        str(data_dir),
        "-h",
        "127.0.0.1",
        "-p",
        str(port),
        *_postgres_socket_arguments(socket_dir),
    ]


def _resolve_postgres_bin_dir(*, execution_dir: Path) -> Path:
    if "SGI_POSTGRES_BIN_DIR" in os.environ:
        configured_value = os.environ.get("SGI_POSTGRES_BIN_DIR", "").strip()
        if not configured_value:
            raise PostgresBinariesUnavailable(
                "SGI_POSTGRES_BIN_DIR is set but empty. Diagnostics preserved at "
                f"{execution_dir}.",
                execution_dir=execution_dir,
            )
        configured_dir = Path(configured_value).expanduser().resolve()
        if _has_required_postgres_binaries(configured_dir):
            return configured_dir
        raise PostgresBinariesUnavailable(
            "SGI_POSTGRES_BIN_DIR does not contain initdb and pg_ctl. "
            f"Diagnostics preserved at {execution_dir}.",
            execution_dir=execution_dir,
        )

    initdb_on_path = shutil.which("initdb")
    pg_ctl_on_path = shutil.which("pg_ctl")
    if initdb_on_path and pg_ctl_on_path:
        initdb_dir = Path(initdb_on_path).resolve().parent
        pg_ctl_dir = Path(pg_ctl_on_path).resolve().parent
        if initdb_dir == pg_ctl_dir and _has_required_postgres_binaries(initdb_dir):
            return initdb_dir

    default_dir = DEFAULT_POSTGRES_BIN_DIR.resolve()
    if _has_required_postgres_binaries(default_dir):
        return default_dir

    raise PostgresBinariesUnavailable(
        "PostgreSQL binaries were not found. Set SGI_POSTGRES_BIN_DIR to run "
        f"temporary-cluster tests. Diagnostics preserved at {execution_dir}.",
        execution_dir=execution_dir,
    )


def _has_required_postgres_binaries(bin_dir: Path) -> bool:
    return all(
        _resolve_executable(bin_dir, executable) is not None
        for executable in ("initdb", "pg_ctl")
    )


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _output_as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value


def _run_command(
    command: list[str],
    *,
    phase: str,
    recorder: _DiagnosticRecorder,
    execution_dir: Path,
    server_log_path: Path | None,
    timeout_seconds: float,
    check: bool = True,
    stdin_text: str | None = None,
    env: Mapping[str, str] | None = None,
) -> CommandResult:
    started_at = _utc_now()
    working_directory = str(PROJECT_ROOT.resolve())
    resolved_executable = str(Path(command[0]).resolve())

    try:
        # On Windows, a PostgreSQL server spawned by ``pg_ctl start`` can inherit
        # PIPE handles and keep ``subprocess.run`` waiting after pg_ctl exits.
        # File-backed capture avoids that handle leak while preserving the stderr
        # needed to distinguish the Codex restricted-token failure from real
        # PostgreSQL startup errors.
        capture_paths: tuple[Path, Path] | None = None
        if phase == "pg_ctl_start":
            capture_paths = (
                execution_dir / "pg_ctl-start.stdout.log",
                execution_dir / "pg_ctl-start.stderr.log",
            )
            with (
                capture_paths[0].open("w", encoding="utf-8", newline="\n") as stdout,
                capture_paths[1].open("w", encoding="utf-8", newline="\n") as stderr,
            ):
                completed = subprocess.run(
                    command,
                    check=False,
                    cwd=working_directory,
                    stdout=stdout,
                    stderr=stderr,
                    text=True,
                    errors="replace",
                    input=stdin_text,
                    timeout=timeout_seconds,
                    env=(dict(env) if env is not None else None),
                )
            stdout_text = capture_paths[0].read_text(encoding="utf-8", errors="replace")
            stderr_text = capture_paths[1].read_text(encoding="utf-8", errors="replace")
        else:
            completed = subprocess.run(
                command,
                check=False,
                cwd=working_directory,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                input=stdin_text,
                timeout=timeout_seconds,
                env=(dict(env) if env is not None else None),
            )
            stdout_text = _output_as_text(completed.stdout)
            stderr_text = _output_as_text(completed.stderr)
        result = CommandResult(
            phase=phase,
            command=tuple(command),
            working_directory=working_directory,
            resolved_executable=resolved_executable,
            exit_code=completed.returncode,
            stdout=stdout_text,
            stderr=stderr_text,
            started_at_utc=started_at,
            finished_at_utc=_utc_now(),
            server_log_path=(str(server_log_path) if server_log_path else None),
        )
    except subprocess.TimeoutExpired as exc:
        result = CommandResult(
            phase=phase,
            command=tuple(command),
            working_directory=working_directory,
            resolved_executable=resolved_executable,
            exit_code=None,
            stdout=_output_as_text(exc.stdout),
            stderr=_output_as_text(exc.stderr),
            started_at_utc=started_at,
            finished_at_utc=_utc_now(),
            server_log_path=(str(server_log_path) if server_log_path else None),
            timed_out=True,
        )
    except OSError as exc:
        result = CommandResult(
            phase=phase,
            command=tuple(command),
            working_directory=working_directory,
            resolved_executable=resolved_executable,
            exit_code=None,
            stdout="",
            stderr=f"{type(exc).__name__}: {exc}",
            started_at_utc=started_at,
            finished_at_utc=_utc_now(),
            server_log_path=(str(server_log_path) if server_log_path else None),
        )

    recorder.record(
        "command",
        phase=result.phase,
        command=list(result.command),
        working_directory=result.working_directory,
        resolved_executable=result.resolved_executable,
        exit_code=result.exit_code,
        stdout=result.stdout,
        stderr=result.stderr,
        started_at_utc=result.started_at_utc,
        finished_at_utc=result.finished_at_utc,
        server_log_path=result.server_log_path,
        timed_out=result.timed_out,
        stdin_provided=stdin_text is not None,
    )

    if check and (result.timed_out or result.exit_code != 0):
        raise _command_error(result, execution_dir=execution_dir)
    return result


def _command_error(
    result: CommandResult,
    *,
    execution_dir: Path,
) -> PostgresCommandError:
    server_log = _read_server_log(result.server_log_path)
    classification = _classify_command_failure(result, server_log=server_log)
    return PostgresCommandError(
        result,
        classification=classification,
        execution_dir=execution_dir,
    )


def _read_server_log(server_log_path: str | None) -> str:
    if not server_log_path:
        return ""
    path = Path(server_log_path)
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _classify_command_failure(result: CommandResult, *, server_log: str) -> str:
    if result.timed_out:
        return "TIMEOUT"
    if result.exit_code is None:
        return "EXECUTABLE_OR_PATH"

    evidence = "\n".join((result.stdout, result.stderr, server_log)).casefold()
    failure_evidence = "\n".join((result.stderr, server_log)).casefold()

    has_explicit_sandbox_evidence = any(
        marker in evidence
        for marker in (
            "restricted token",
            "token restrito",
            "informação restrita",
            "informacao restrita",
        )
    )
    has_generic_permission_evidence = any(
        marker in evidence
        for marker in (
            "access is denied",
            "acesso negado",
            "permission denied",
            "operation not permitted",
        )
    )
    has_directory_or_acl_evidence = any(
        marker in failure_evidence
        for marker in (
            "could not create directory",
            "could not open file",
            "access control list",
        )
    )

    if has_explicit_sandbox_evidence:
        return "PERMISSION_OR_SANDBOX"
    if has_generic_permission_evidence and has_directory_or_acl_evidence:
        return "DIRECTORY_OR_ACL"
    if has_generic_permission_evidence:
        return "PERMISSION_OR_SANDBOX"
    if any(
        marker in evidence
        for marker in (
            "address already in use",
            "could not bind",
            "bind()",
            "port is already",
        )
    ):
        return "PORT"
    if any(
        marker in evidence
        for marker in (
            "postmaster.pid",
            "another server might be running",
            "server is already running",
        )
    ):
        return "RESIDUAL_PROCESS"
    if any(marker in failure_evidence for marker in ("locale", "encoding mismatch")):
        return "CONFIGURATION_OR_LOCALE"
    if has_directory_or_acl_evidence:
        return "DIRECTORY_OR_ACL"
    if result.phase.endswith("version"):
        return "VERSION"
    if result.phase == "initdb":
        return "INITDB"
    return "CAUSE_NOT_ISOLATED"


def _probe_external_database(
    database_url: str,
    *,
    recorder: _DiagnosticRecorder,
    execution_dir: Path,
) -> None:
    recorder.record(
        "external_database_probe_started",
        mode="external_url",
        database_url=redact_database_url(database_url),
        operation="read_only_select_1",
    )
    try:
        with psycopg.connect(
            database_url,
            autocommit=True,
            connect_timeout=10,
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                row = cursor.fetchone()
                if row != (1,):
                    raise RuntimeError("Unexpected result from PostgreSQL probe.")
    except Exception as exc:
        classification = _classify_external_database_failure(exc)
        recorder.record(
            "external_database_probe_failed",
            mode="external_url",
            database_url=redact_database_url(database_url),
            exception_type=type(exc).__name__,
            detail="Connection details omitted to prevent credential disclosure.",
            fallback_attempted=False,
            classification=classification,
        )
        raise PostgresTestSupportError(
            "Configured SGI_TEST_DATABASE_URL could not be validated. No temporary "
            f"cluster fallback was attempted. Diagnostics preserved at {execution_dir}.",
            classification=classification,
            execution_dir=execution_dir,
        ) from None

    recorder.record(
        "external_database_probe_succeeded",
        mode="external_url",
        database_url=redact_database_url(database_url),
        operation="read_only_select_1",
    )


def _classify_external_database_failure(exc: Exception) -> str:
    evidence = str(exc).casefold()
    if "timeout" in evidence or "timed out" in evidence or "tempo esgotado" in evidence:
        return "TIMEOUT"
    return "CAUSE_NOT_ISOLATED"


def _pg_ctl_command(bin_dir: Path, data_dir: Path, *arguments: str) -> list[str]:
    executable = _resolve_executable(bin_dir, "pg_ctl")
    if executable is None:
        raise RuntimeError("pg_ctl disappeared after PostgreSQL binary resolution.")
    return [str(executable), "-D", str(data_dir), *arguments]


def _pg_ctl_server_options(*, port: int, socket_dir: Path) -> str:
    """Build the value forwarded by pg_ctl's ``-o`` option to postgres.

    ``pg_ctl`` receives this as one argv element, but subsequently parses it to
    create the postgres command line.  A path with spaces therefore needs its
    own quotes *inside* that element; passing a list to ``subprocess`` only
    protects the first boundary (Python -> pg_ctl), not the second one
    (pg_ctl -> postgres).  Double quotes are understood by pg_ctl on both
    Windows and POSIX builds.  Test artifact paths are generated by us and do
    not contain quotes; escape defensively so the option remains one value.
    """
    if os.name == "nt":
        # PostgreSQL 16 on Windows supports Unix-domain sockets, but their
        # generated filename has a 107-byte limit.  The disposable suite uses
        # only its loopback TCP DSN, so explicitly disable that unused socket
        # instead of moving the operational path or weakening isolation.
        return f'-p {port} -h 127.0.0.1 -k ""'

    socket_value = str(socket_dir).replace('"', r'\"')
    return f'-p {port} -h 127.0.0.1 -k "{socket_value}"'


def _postgres_socket_arguments(socket_dir: Path) -> list[str]:
    if os.name == "nt":
        return ["-k", ""]
    return ["-k", str(socket_dir)]


def _decode_windows_ansi_path(raw_path: bytes) -> str:
    """Decode a Windows filesystem path with the active ANSI code page."""
    return raw_path.decode("mbcs")


def _decode_postgres_data_directory(encoded_path: str) -> str:
    """Decode PostgreSQL's bytea representation of ``data_directory``.

    Linux clusters report this value using the UTF-8 database encoding.  The
    Windows PostgreSQL 16 build can instead return the filesystem path in the
    active ANSI code page even after ``initdb -E UTF8``.  Accept that documented
    platform boundary only on Windows so an accented operational path remains
    verifiable without moving it.
    """
    raw_path = bytes.fromhex(encoded_path)
    try:
        return raw_path.decode("utf-8")
    except UnicodeDecodeError:
        if os.name != "nt":
            raise
        return _decode_windows_ansi_path(raw_path)


def _is_windows_restricted_pg_ctl_start_failure(
    result: CommandResult,
    *,
    server_log: str,
) -> bool:
    if result.phase != "pg_ctl_start":
        return False
    if result.timed_out or result.exit_code != 1:
        return False
    evidence = "\n".join((result.stdout, result.stderr, server_log)).casefold()
    return (
        "restricted token" in evidence
        and "error code 87" in evidence
        and "error code 3" in evidence
    )


def _read_text_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _start_direct_postgres(
    *,
    bin_dir: Path,
    data_dir: Path,
    port: int,
    socket_dir: Path,
    recorder: _DiagnosticRecorder,
    execution_dir: Path,
    server_log_path: Path,
) -> _DirectPostgresProcess:
    command = _postgres_direct_command(bin_dir, data_dir, port, socket_dir)
    stdout_path = execution_dir / "postgres.stdout.log"
    stdout_handle = stdout_path.open("w", encoding="utf-8", newline="\n")
    stderr_handle = server_log_path.open("a", encoding="utf-8", newline="\n")
    direct_env = os.environ.copy()
    direct_env.pop("PG_RESTRICT_EXEC", None)
    direct_env.pop("PGPASSWORD", None)
    try:
        process = subprocess.Popen(
            command,
            cwd=str(PROJECT_ROOT.resolve()),
            env=direct_env,
            stdin=subprocess.DEVNULL,
            stdout=stdout_handle,
            stderr=stderr_handle,
            shell=False,
        )
    except OSError as exc:
        stdout_handle.close()
        stderr_handle.close()
        result = CommandResult(
            phase="postgres_direct_start",
            command=tuple(command),
            working_directory=str(PROJECT_ROOT.resolve()),
            resolved_executable=str(Path(command[0]).resolve()),
            exit_code=None,
            stdout="",
            stderr=f"{type(exc).__name__}: {exc}",
            started_at_utc=_utc_now(),
            finished_at_utc=_utc_now(),
            server_log_path=str(server_log_path),
        )
        recorder.record(
            "postgres_direct_start_failed",
            exception_type=type(exc).__name__,
            classification="EXECUTABLE_OR_PATH",
        )
        raise _command_error(result, execution_dir=execution_dir) from None

    recorder.record(
        "postgres_direct_process_started",
        pid=process.pid,
        command=command,
        executable=str(Path(command[0]).resolve()),
        stdout_path=str(stdout_path),
        server_log_path=str(server_log_path),
        shell=False,
    )
    return _DirectPostgresProcess(
        process=process,
        stdout_handle=stdout_handle,
        stderr_handle=stderr_handle,
        stdout_path=stdout_path,
    )


def _wait_for_direct_postgres_ready(
    direct_process: _DirectPostgresProcess,
    *,
    admin_dsn: str,
    bin_dir: Path,
    data_dir: Path,
    port: int,
    socket_dir: Path,
    recorder: _DiagnosticRecorder,
    execution_dir: Path,
    server_log_path: Path,
    timeout_seconds: float = 45,
) -> None:
    command = _postgres_direct_command(bin_dir, data_dir, port, socket_dir)
    started_at = _utc_now()
    deadline = time.monotonic() + timeout_seconds
    attempts = 0
    while time.monotonic() < deadline:
        attempts += 1
        exit_code = direct_process.process.poll()
        if exit_code is not None:
            result = CommandResult(
                phase="postgres_direct_readiness",
                command=tuple(command),
                working_directory=str(PROJECT_ROOT.resolve()),
                resolved_executable=str(Path(command[0]).resolve()),
                exit_code=exit_code,
                stdout=_read_text_file(direct_process.stdout_path),
                stderr=_read_text_file(server_log_path),
                started_at_utc=started_at,
                finished_at_utc=_utc_now(),
                server_log_path=str(server_log_path),
            )
            recorder.record(
                "postgres_direct_process_exited_before_readiness",
                exit_code=exit_code,
                attempts=attempts,
            )
            raise _command_error(result, execution_dir=execution_dir)

        try:
            with psycopg.connect(
                admin_dsn,
                autocommit=True,
                connect_timeout=1,
            ) as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT 1")
                    if cursor.fetchone() == (1,):
                        recorder.record(
                            "postgres_direct_readiness_succeeded",
                            pid=direct_process.process.pid,
                            attempts=attempts,
                            operation="select_1",
                        )
                        return
        except Exception:
            pass
        time.sleep(0.25)

    result = CommandResult(
        phase="postgres_direct_readiness",
        command=tuple(command),
        working_directory=str(PROJECT_ROOT.resolve()),
        resolved_executable=str(Path(command[0]).resolve()),
        exit_code=direct_process.process.poll(),
        stdout=_read_text_file(direct_process.stdout_path),
        stderr=_read_text_file(server_log_path),
        started_at_utc=started_at,
        finished_at_utc=_utc_now(),
        server_log_path=str(server_log_path),
        timed_out=True,
    )
    recorder.record(
        "postgres_direct_readiness_timed_out",
        pid=direct_process.process.pid,
        attempts=attempts,
        timeout_seconds=timeout_seconds,
    )
    raise _command_error(result, execution_dir=execution_dir)


def _close_direct_postgres_handles(direct_process: _DirectPostgresProcess) -> None:
    for handle in (direct_process.stdout_handle, direct_process.stderr_handle):
        try:
            handle.close()
        except OSError:
            pass


def _attempt_stop_after_failed_start(
    *,
    bin_dir: Path,
    data_dir: Path,
    recorder: _DiagnosticRecorder,
    execution_dir: Path,
    server_log_path: Path,
) -> None:
    status = _run_command(
        _pg_ctl_command(bin_dir, data_dir, "status"),
        phase="failed_start_status",
        recorder=recorder,
        execution_dir=execution_dir,
        server_log_path=server_log_path,
        timeout_seconds=15,
        check=False,
    )
    if status.exit_code == 3:
        recorder.record(
            "failed_start_recovery",
            cluster_active=False,
            graceful_stop_attempted=False,
            data_preserved=True,
        )
        return

    initial_state: bool | str = True if status.exit_code == 0 else "unknown"
    status_classification = (
        None
        if status.exit_code == 0
        else _classify_command_failure(status, server_log=_read_server_log(str(server_log_path)))
    )

    stop = _run_command(
        _pg_ctl_command(bin_dir, data_dir, "-m", "fast", "-t", "30", "-w", "stop"),
        phase="failed_start_graceful_stop",
        recorder=recorder,
        execution_dir=execution_dir,
        server_log_path=server_log_path,
        timeout_seconds=40,
        check=False,
    )
    verification_exit_code: int | None = None
    stop_confirmed = False
    if stop.exit_code == 0 and not stop.timed_out:
        verification = _run_command(
            _pg_ctl_command(bin_dir, data_dir, "status"),
            phase="failed_start_post_stop_status",
            recorder=recorder,
            execution_dir=execution_dir,
            server_log_path=server_log_path,
            timeout_seconds=15,
            check=False,
        )
        verification_exit_code = verification.exit_code
        stop_confirmed = verification.exit_code == 3 and not verification.timed_out
    recorder.record(
        "failed_start_recovery",
        cluster_active=initial_state,
        initial_status_exit_code=status.exit_code,
        initial_status_classification=status_classification,
        graceful_stop_attempted=True,
        graceful_stop_exit_code=stop.exit_code,
        graceful_stop_timed_out=stop.timed_out,
        post_stop_status_exit_code=verification_exit_code,
        graceful_stop_confirmed=stop_confirmed,
        data_preserved=True,
    )


def _validate_cleanup_data_dir(data_dir: Path) -> Path:
    root = POSTGRES_ARTIFACTS_ROOT.resolve()
    resolved = data_dir.resolve()
    try:
        relative = resolved.relative_to(root)
    except ValueError as exc:
        raise PostgresTestSupportError(
            f"Refusing cleanup outside {root}.",
            classification="DIRECTORY_OR_ACL",
            execution_dir=data_dir.parent,
        ) from exc

    if len(relative.parts) != 2 or relative.parts[-1] != "data":
        raise PostgresTestSupportError(
            f"Refusing cleanup of unexpected path under {root}.",
            classification="DIRECTORY_OR_ACL",
            execution_dir=data_dir.parent,
        )
    return resolved


def _is_cleanup_access_denied(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and (
        isinstance(exc, PermissionError)
        or getattr(exc, "errno", None) in {errno.EACCES, errno.EPERM}
        or getattr(exc, "winerror", None) == 5
    )


def _build_readonly_cleanup_handler(
    cleanup_root: Path,
    recorder: _DiagnosticRecorder,
) -> Callable[[Any, str, tuple[Any, BaseException, Any]], None]:
    def handler(func: Any, path: str, exc_info: tuple[Any, BaseException, Any]) -> None:
        exc = exc_info[1]
        if os.name != "nt" or not _is_cleanup_access_denied(exc):
            raise exc

        target = Path(path).resolve()
        try:
            relative = target.relative_to(cleanup_root)
        except ValueError:
            recorder.record(
                "temporary_data_cleanup_remediation_rejected",
                classification="DIRECTORY_OR_ACL",
                reason="failing_path_outside_validated_data_directory",
            )
            raise exc

        try:
            target.chmod(target.stat().st_mode | stat.S_IWRITE)
            recorder.record(
                "temporary_data_cleanup_readonly_remediated",
                classification="DIRECTORY_OR_ACL",
                relative_path=str(relative) or ".",
                original_exception_type=type(exc).__name__,
                original_errno=getattr(exc, "errno", None),
                original_winerror=getattr(exc, "winerror", None),
            )
            func(path)
        except OSError as remediation_error:
            recorder.record(
                "temporary_data_cleanup_readonly_remediation_failed",
                classification="DIRECTORY_OR_ACL",
                relative_path=str(relative) or ".",
                exception_type=type(remediation_error).__name__,
                errno=getattr(remediation_error, "errno", None),
                winerror=getattr(remediation_error, "winerror", None),
            )
            raise

    return handler


def _remove_data_dir_after_safe_stop(
    data_dir: Path,
    *,
    recorder: _DiagnosticRecorder,
) -> None:
    resolved = _validate_cleanup_data_dir(data_dir)
    attempts = 1 + len(CLEANUP_RETRY_DELAYS_SECONDS)
    for attempt in range(1, attempts + 1):
        try:
            shutil.rmtree(
                resolved,
                onerror=_build_readonly_cleanup_handler(resolved, recorder),
            )
            break
        except OSError as exc:
            if attempt < attempts and _is_cleanup_access_denied(exc):
                delay = CLEANUP_RETRY_DELAYS_SECONDS[attempt - 1]
                recorder.record(
                    "temporary_data_cleanup_retry_scheduled",
                    classification="DIRECTORY_OR_ACL",
                    attempt=attempt,
                    max_attempts=attempts,
                    delay_seconds=delay,
                    exception_type=type(exc).__name__,
                    errno=getattr(exc, "errno", None),
                    winerror=getattr(exc, "winerror", None),
                )
                time.sleep(delay)
                continue

            recorder.record(
                "temporary_data_cleanup_failed",
                classification="DIRECTORY_OR_ACL",
                attempt=attempt,
                max_attempts=attempts,
                exception_type=type(exc).__name__,
                errno=getattr(exc, "errno", None),
                winerror=getattr(exc, "winerror", None),
                data_path=str(resolved),
                data_may_be_partially_preserved=True,
            )
            raise PostgresTestSupportError(
                "Temporary PostgreSQL data cleanup failed after a confirmed stop. "
                f"Diagnostics preserved at {data_dir.parent}.",
                classification="DIRECTORY_OR_ACL",
                execution_dir=data_dir.parent,
            ) from None
    recorder.record(
        "temporary_data_removed",
        removed_path=str(resolved),
        attempts=attempt,
        diagnostic_and_server_logs_preserved=True,
    )


@dataclass(slots=True)
class PostgresTestCluster:
    execution_dir: Path
    mode: PostgresMode
    diagnostic_path: Path
    _dsn: str = field(repr=False)
    _recorder: _DiagnosticRecorder = field(repr=False)
    data_dir: Path | None = None
    bin_dir: Path | None = None
    port: int | None = None
    user: str | None = None
    server_log_path: Path | None = None
    cluster_id: str | None = None
    database_name: str | None = None
    authorization_path: Path | None = None
    _direct_process: _DirectPostgresProcess | None = field(default=None, repr=False)
    _server_stopped: bool = field(default=False, repr=False)
    _stopped: bool = field(default=False, repr=False)

    @classmethod
    def start(cls) -> "PostgresTestCluster":
        try:
            execution_dir = _new_execution_directory()
        except OSError as exc:
            raise _filesystem_support_error(
                operation="create_execution_directory",
                exc=exc,
                recorder=None,
                execution_dir=POSTGRES_ARTIFACTS_ROOT,
            ) from None
        database_url_is_configured = "SGI_TEST_DATABASE_URL" in os.environ
        database_url = os.environ.get("SGI_TEST_DATABASE_URL", "")
        secrets = _database_url_secrets(database_url) if database_url_is_configured else ()
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = _DiagnosticRecorder(diagnostic_path, secrets=secrets)

        recorder.record(
            "execution_started",
            working_directory=str(PROJECT_ROOT.resolve()),
            execution_dir=str(execution_dir),
            diagnostic_path=str(diagnostic_path),
            python_executable=str(Path(sys.executable).resolve()),
            python_version=sys.version,
            sgi_test_database_url_configured=database_url_is_configured,
            sgi_postgres_bin_dir_configured="SGI_POSTGRES_BIN_DIR" in os.environ,
        )

        if database_url_is_configured:
            if not database_url.strip():
                recorder.record(
                    "external_database_configuration_failed",
                    reason="SGI_TEST_DATABASE_URL is set but empty.",
                    fallback_attempted=False,
                )
                raise PostgresTestSupportError(
                    "SGI_TEST_DATABASE_URL is set but empty. No temporary cluster "
                    f"fallback was attempted. Diagnostics preserved at {execution_dir}.",
                    classification="CONFIGURATION_OR_LOCALE",
                    execution_dir=execution_dir,
                )

            try:
                database_name = _require_isolated_test_database(database_url)
            except ValueError as exc:
                recorder.record(
                    "external_database_configuration_failed",
                    reason=str(exc),
                    fallback_attempted=False,
                )
                raise PostgresTestSupportError(
                    str(exc),
                    classification="CONFIGURATION_OR_LOCALE",
                    execution_dir=execution_dir,
                ) from None

            _probe_external_database(
                database_url,
                recorder=recorder,
                execution_dir=execution_dir,
            )
            recorder.record(
                "cluster_ready",
                mode="external_url",
                database_name=database_name,
                local_postgres_commands_started=False,
                database_instance_administered=False,
            )
            return cls(
                execution_dir=execution_dir,
                mode="external_url",
                diagnostic_path=diagnostic_path,
                _dsn=database_url,
                _recorder=recorder,
            )

        return cls._start_temporary(
            execution_dir=execution_dir,
            diagnostic_path=diagnostic_path,
            recorder=recorder,
        )

    @classmethod
    def start_disposable(cls) -> "PostgresTestCluster":
        """Start only a cluster owned by this test run; never probe an external URL."""
        if "SGI_TEST_DATABASE_URL" in os.environ:
            raise PostgresTestSupportError(
                "SGI_TEST_DATABASE_URL is not permitted for P08 disposable-cluster tests.",
                classification="CONFIGURATION_OR_LOCALE",
                execution_dir=POSTGRES_ARTIFACTS_ROOT,
            )
        return cls.start()

    @classmethod
    def _start_temporary(
        cls,
        *,
        execution_dir: Path,
        diagnostic_path: Path,
        recorder: _DiagnosticRecorder,
    ) -> "PostgresTestCluster":
        data_dir = execution_dir / "data"
        socket_dir = execution_dir / "socket"
        server_log_path = execution_dir / "server.log"
        try:
            server_log_path.touch(exist_ok=False)
            socket_dir.mkdir()
        except OSError as exc:
            raise _filesystem_support_error(
                operation="create_temporary_cluster_paths",
                exc=exc,
                recorder=recorder,
                execution_dir=execution_dir,
            ) from None

        try:
            bin_dir = _resolve_postgres_bin_dir(execution_dir=execution_dir)
        except PostgresBinariesUnavailable:
            recorder.record(
                "postgres_binaries_unavailable",
                classification="EXECUTABLE_OR_PATH",
                server_log_path=str(server_log_path),
            )
            raise

        initdb = _resolve_executable(bin_dir, "initdb")
        pg_ctl = _resolve_executable(bin_dir, "pg_ctl")
        assert initdb is not None
        assert pg_ctl is not None

        recorder.record(
            "temporary_cluster_configuration",
            mode="temporary",
            bin_dir=str(bin_dir),
            initdb_executable=str(initdb),
            pg_ctl_executable=str(pg_ctl),
            data_dir=str(data_dir),
            socket_dir=str(socket_dir),
            server_log_path=str(server_log_path),
        )

        pg_ctl_version = _run_command(
            [str(pg_ctl), "--version"],
            phase="pg_ctl_version",
            recorder=recorder,
            execution_dir=execution_dir,
            server_log_path=server_log_path,
            timeout_seconds=15,
            check=False,
        )
        initdb_version = _run_command(
            [str(initdb), "--version"],
            phase="initdb_version",
            recorder=recorder,
            execution_dir=execution_dir,
            server_log_path=server_log_path,
            timeout_seconds=15,
            check=False,
        )
        recorder.record(
            "version_diagnostics_completed",
            pg_ctl_exit_code=pg_ctl_version.exit_code,
            pg_ctl_timed_out=pg_ctl_version.timed_out,
            initdb_exit_code=initdb_version.exit_code,
            initdb_timed_out=initdb_version.timed_out,
        )
        for version_result in (pg_ctl_version, initdb_version):
            if version_result.timed_out or version_result.exit_code != 0:
                raise _command_error(version_result, execution_dir=execution_dir)

        try:
            data_dir.mkdir(exist_ok=False)
        except OSError as exc:
            raise _filesystem_support_error(
                operation="create_data_directory",
                exc=exc,
                recorder=recorder,
                execution_dir=execution_dir,
            ) from None
        try:
            port = _find_free_port()
        except OSError as exc:
            classification = (
                "PERMISSION_OR_SANDBOX"
                if isinstance(exc, PermissionError)
                else "PORT"
            )
            raise _filesystem_support_error(
                operation="reserve_local_port",
                exc=exc,
                recorder=recorder,
                execution_dir=execution_dir,
                classification=classification,
            ) from None
        user = "sgi_test"
        password = secure_secrets.token_hex(24)
        recorder.secrets = (*recorder.secrets, password)
        password_file = execution_dir / "initdb-password.txt"
        initdb_succeeded = False
        start_attempted = False
        direct_process: _DirectPostgresProcess | None = None

        try:
            _write_temporary_credential(
                password_file,
                password,
                recorder=recorder,
                execution_dir=execution_dir,
            )
            try:
                _run_command(
                    [
                        str(initdb),
                        "-D",
                        str(data_dir),
                        "-A",
                        "scram-sha-256",
                        f"--pwfile={password_file}",
                        "-U",
                        user,
                        "-E",
                        "UTF8",
                    ],
                    phase="initdb",
                    recorder=recorder,
                    execution_dir=execution_dir,
                    server_log_path=server_log_path,
                    timeout_seconds=60,
                    env={**os.environ, "PG_RESTRICT_EXEC": "1"},
                )
            finally:
                _scrub_and_remove_temporary_credential(
                    password_file,
                    recorder=recorder,
                    execution_dir=execution_dir,
                )
            initdb_succeeded = True
            start_attempted = True
            try:
                _run_command(
                    [
                        str(pg_ctl),
                        "-D",
                        str(data_dir),
                        "-l",
                        str(server_log_path),
                        "-o",
                        _pg_ctl_server_options(port=port, socket_dir=socket_dir),
                        "-t",
                        "30",
                        "-w",
                        "start",
                    ],
                    phase="pg_ctl_start",
                    recorder=recorder,
                    execution_dir=execution_dir,
                    server_log_path=server_log_path,
                    timeout_seconds=45,
                )
            except PostgresCommandError as start_error:
                server_log = _read_server_log(str(server_log_path))
                if not _is_windows_restricted_pg_ctl_start_failure(
                    start_error.result,
                    server_log=server_log,
                ):
                    raise

                status = _run_command(
                    _pg_ctl_command(bin_dir, data_dir, "status"),
                    phase="pg_ctl_start_fallback_status",
                    recorder=recorder,
                    execution_dir=execution_dir,
                    server_log_path=server_log_path,
                    timeout_seconds=15,
                    check=False,
                )
                if status.exit_code != 3 or status.timed_out:
                    recorder.record(
                        "postgres_direct_fallback_rejected",
                        reason="pg_ctl status did not confirm that no server was active",
                        status_exit_code=status.exit_code,
                        status_timed_out=status.timed_out,
                    )
                    raise start_error

                recorder.record(
                    "postgres_direct_fallback_started",
                    reason="pg_ctl restricted-token failure confirmed with no active server",
                    pg_ctl_exit_code=start_error.result.exit_code,
                    pg_ctl_status_exit_code=status.exit_code,
                )
                direct_process = _start_direct_postgres(
                    bin_dir=bin_dir,
                    data_dir=data_dir,
                    port=port,
                    socket_dir=socket_dir,
                    recorder=recorder,
                    execution_dir=execution_dir,
                    server_log_path=server_log_path,
                )
                admin_dsn = (
                    f"postgresql://{user}:{password}@127.0.0.1:{port}/postgres"
                )
                _wait_for_direct_postgres_ready(
                    direct_process,
                    admin_dsn=admin_dsn,
                    bin_dir=bin_dir,
                    data_dir=data_dir,
                    port=port,
                    socket_dir=socket_dir,
                    recorder=recorder,
                    execution_dir=execution_dir,
                    server_log_path=server_log_path,
                )

            database_name = "sgi_test_runtime"
            admin_dsn = (
                f"postgresql://{user}:{password}@127.0.0.1:{port}/postgres"
            )
            _create_temporary_test_database(admin_dsn, database_name)
            recorder.record(
                "temporary_test_database_created",
                database_name=database_name,
            )
            with psycopg.connect(admin_dsn) as connection:
                identity_row = connection.execute(
                    """
                    SELECT encode(textsend(current_setting('data_directory')), 'hex'),
                           (pg_control_system()).system_identifier::text
                    """
                ).fetchone()
                connection.commit()
            if identity_row is None or not identity_row[0] or not identity_row[1]:
                raise PostgresTestSupportError(
                    "Disposable PostgreSQL cluster identity could not be established.",
                    classification="SERVER_IDENTITY",
                    execution_dir=execution_dir,
                )
            effective_data_dir = Path(
                _decode_postgres_data_directory(str(identity_row[0]))
            ).resolve()
            if effective_data_dir != data_dir.resolve():
                raise PostgresTestSupportError(
                    "Disposable PostgreSQL reported a data directory different from the started cluster.",
                    classification="SERVER_IDENTITY",
                    execution_dir=execution_dir,
                )
            cluster_system_identifier = str(identity_row[1])
            cluster_id = execution_dir.name
            authorization_path = execution_dir / "authorization.json"
            authorization = IsolatedTargetAuthorization(
                authorization_id=f"sgi-test-cluster:{cluster_id}",
                cluster_id=cluster_id,
                mode="temporary",
                host="127.0.0.1",
                port=port,
                database_name=database_name,
                user=user,
                data_dir=str(data_dir.resolve()),
                marker_path=str(authorization_path.resolve()),
                cluster_system_identifier=cluster_system_identifier,
            )
            authorization_path.write_text(
                json.dumps(authorization.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
                newline="\n",
            )
            recorder.record(
                "temporary_cluster_authorization_written",
                authorization_id=authorization.authorization_id,
                authorization_path=str(authorization_path),
                data_dir=str(data_dir),
                database_name=database_name,
                port=port,
                cluster_system_identifier=cluster_system_identifier,
            )
        except Exception as exc:
            if initdb_succeeded and start_attempted:
                try:
                    _attempt_stop_after_failed_start(
                        bin_dir=bin_dir,
                        data_dir=data_dir,
                        recorder=recorder,
                        execution_dir=execution_dir,
                        server_log_path=server_log_path,
                    )
                except Exception as recovery_error:
                    try:
                        recorder.record(
                            "failed_start_recovery_internal_error",
                            exception_type=type(recovery_error).__name__,
                            original_failure_preserved=True,
                            data_preserved=True,
                        )
                    except OSError:
                        pass
            if direct_process is not None:
                try:
                    direct_process.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    try:
                        recorder.record(
                            "postgres_direct_process_cleanup_timeout",
                            pid=direct_process.process.pid,
                            data_preserved=True,
                        )
                    except OSError:
                        pass
                _close_direct_postgres_handles(direct_process)
            try:
                recorder.record(
                    "cluster_start_failed",
                    mode="temporary",
                    classification=getattr(exc, "classification", "CAUSE_NOT_ISOLATED"),
                    exception_type=type(exc).__name__,
                    data_preserved=True,
                    data_dir=str(data_dir),
                    server_log_path=str(server_log_path),
                    diagnostic_path=str(diagnostic_path),
                )
            except OSError:
                pass
            raise

        recorder.record(
            "cluster_ready",
            mode="temporary",
            port=port,
            database_name=database_name,
            data_dir=str(data_dir),
            server_log_path=str(server_log_path),
        )
        return cls(
            execution_dir=execution_dir,
            mode="temporary",
            diagnostic_path=diagnostic_path,
            data_dir=data_dir,
            bin_dir=bin_dir,
            port=port,
            user=user,
            server_log_path=server_log_path,
            cluster_id=cluster_id,
            database_name=database_name,
            authorization_path=authorization_path,
            _direct_process=direct_process,
            _dsn=(
                f"postgresql://{user}:{password}@127.0.0.1:{port}/{database_name}"
            ),
            _recorder=recorder,
        )

    @property
    def dsn(self) -> str:
        return self._dsn

    @property
    def authorization(self) -> IsolatedTargetAuthorization:
        if self.authorization_path is None:
            raise PostgresTestSupportError(
                "This PostgreSQL test cluster has no disposable authorization marker.",
                classification="CONFIGURATION_OR_LOCALE",
                execution_dir=self.execution_dir,
            )
        return load_isolated_target_authorization(self.authorization_path)

    def stop(self) -> None:
        if self._stopped:
            self._recorder.record("cluster_stop_skipped", reason="already_stopped")
            return

        if self.mode == "external_url":
            self._recorder.record(
                "external_database_released",
                database_instance_administered=False,
                schema_or_database_removed=False,
            )
            self._stopped = True
            return

        assert self.bin_dir is not None
        assert self.data_dir is not None
        assert self.server_log_path is not None

        if not self._server_stopped:
            stop = _run_command(
                _pg_ctl_command(
                    self.bin_dir,
                    self.data_dir,
                    "-m",
                    "fast",
                    "-t",
                    "30",
                    "-w",
                    "stop",
                ),
                phase="pg_ctl_stop",
                recorder=self._recorder,
                execution_dir=self.execution_dir,
                server_log_path=self.server_log_path,
                timeout_seconds=40,
                check=False,
            )
            if stop.exit_code != 0 or stop.timed_out:
                self._recorder.record(
                    "cluster_stop_failed",
                    classification=_classify_command_failure(
                        stop,
                        server_log=_read_server_log(str(self.server_log_path)),
                    ),
                    data_preserved=True,
                )
                raise _command_error(stop, execution_dir=self.execution_dir)

            status = _run_command(
                _pg_ctl_command(self.bin_dir, self.data_dir, "status"),
                phase="post_stop_status",
                recorder=self._recorder,
                execution_dir=self.execution_dir,
                server_log_path=self.server_log_path,
                timeout_seconds=15,
                check=False,
            )
            if status.exit_code != 3:
                if status.exit_code == 0:
                    classification = "RESIDUAL_PROCESS"
                else:
                    classification = _classify_command_failure(
                        status,
                        server_log=_read_server_log(str(self.server_log_path)),
                    )
                self._recorder.record(
                    "post_stop_state_uncertain",
                    classification=classification,
                    status_exit_code=status.exit_code,
                    data_preserved=True,
                )
                raise PostgresTestSupportError(
                    "PostgreSQL stop could not be confirmed; temporary data was preserved. "
                    f"Diagnostics are at {self.execution_dir}.",
                    classification=classification,
                    execution_dir=self.execution_dir,
                )
            if self._direct_process is not None:
                try:
                    self._direct_process.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self._recorder.record(
                        "postgres_direct_process_stop_timeout",
                        pid=self._direct_process.process.pid,
                        data_preserved=True,
                    )
                    raise PostgresTestSupportError(
                        "Direct PostgreSQL process did not exit after pg_ctl stop. "
                        f"Diagnostics are at {self.execution_dir}.",
                        classification="RESIDUAL_PROCESS",
                        execution_dir=self.execution_dir,
                    ) from None
                finally:
                    _close_direct_postgres_handles(self._direct_process)
                self._recorder.record(
                    "postgres_direct_process_stopped",
                    pid=self._direct_process.process.pid,
                    exit_code=self._direct_process.process.returncode,
                )
                self._direct_process = None
            self._server_stopped = True
        else:
            self._recorder.record(
                "postgres_stop_skipped",
                reason="stop_already_confirmed",
                cleanup_retry=True,
            )

        _remove_data_dir_after_safe_stop(self.data_dir, recorder=self._recorder)
        self._recorder.record(
            "cluster_stopped",
            mode="temporary",
            stop_confirmed=True,
            server_log_path=str(self.server_log_path),
            diagnostic_path=str(self.diagnostic_path),
        )
        self._stopped = True
