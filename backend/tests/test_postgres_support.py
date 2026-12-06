from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import psycopg

from backend.tests import postgres_support
from backend.tests.postgres_support import (
    CommandResult,
    PostgresCommandError,
    PostgresTestCluster,
    PostgresTestSupportError,
)


class PostgresSupportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.artifacts_root = Path(self.temporary_directory.name) / "test-postgres"
        self.bin_dir = Path(self.temporary_directory.name) / "postgres-bin"
        self.bin_dir.mkdir()
        (self.bin_dir / "initdb.exe").touch()
        (self.bin_dir / "pg_ctl.exe").touch()
        (self.bin_dir / "postgres.exe").touch()
        self.artifacts_patch = patch.object(
            postgres_support,
            "POSTGRES_ARTIFACTS_ROOT",
            self.artifacts_root,
        )
        self.artifacts_patch.start()

    def tearDown(self) -> None:
        self.artifacts_patch.stop()
        self.temporary_directory.cleanup()

    def test_configured_url_is_deterministic_and_never_starts_local_tools(self) -> None:
        database_url = (
            "postgresql://sensitive-user:sensitive-password@db.example/"
            "sgi_test_support?sslmode=require&token=sensitive-token"
        )

        with (
            patch.dict(
                os.environ,
                {"SGI_TEST_DATABASE_URL": database_url},
                clear=True,
            ),
            patch.object(postgres_support, "_probe_external_database") as probe,
            patch.object(postgres_support, "_resolve_postgres_bin_dir") as resolver,
            patch.object(postgres_support, "_run_command") as command_runner,
        ):
            cluster = PostgresTestCluster.start()
            cluster.stop()

        self.assertEqual(cluster.mode, "external_url")
        self.assertEqual(cluster.dsn, database_url)
        self.assertNotIn(database_url, repr(cluster))
        probe.assert_called_once()
        resolver.assert_not_called()
        command_runner.assert_not_called()

        diagnostic = cluster.diagnostic_path.read_text(encoding="utf-8")
        for secret in (
            database_url,
            "sensitive-user",
            "sensitive-password",
            "sensitive-token",
        ):
            self.assertNotIn(secret, diagnostic)
        self.assertIn("external_database_released", diagnostic)

    def test_configured_url_failure_never_falls_back_to_temporary_cluster(self) -> None:
        database_url = "postgresql://user:secret@db.example/sgi_test_support"

        with (
            patch.dict(
                os.environ,
                {"SGI_TEST_DATABASE_URL": database_url},
                clear=True,
            ),
            patch.object(
                psycopg,
                "connect",
                side_effect=psycopg.OperationalError(
                    f"connection failed for {database_url} and secret"
                ),
            ),
            patch.object(postgres_support, "_resolve_postgres_bin_dir") as resolver,
            patch.object(postgres_support, "_run_command") as command_runner,
        ):
            with self.assertRaises(PostgresTestSupportError) as raised:
                PostgresTestCluster.start()

        resolver.assert_not_called()
        command_runner.assert_not_called()
        self.assertEqual(raised.exception.classification, "CAUSE_NOT_ISOLATED")
        self.assertNotIn(database_url, str(raised.exception))
        self.assertNotIn("secret", str(raised.exception))
        self.assertTrue(raised.exception.__suppress_context__)

        diagnostic = (
            raised.exception.execution_dir / "diagnostic.jsonl"
        ).read_text(encoding="utf-8")
        self.assertNotIn(database_url, diagnostic)
        self.assertNotIn("secret", diagnostic)
        self.assertIn("fallback", diagnostic)

    def test_empty_configured_url_is_an_error_without_local_fallback(self) -> None:
        with (
            patch.dict(os.environ, {"SGI_TEST_DATABASE_URL": ""}, clear=True),
            patch.object(postgres_support, "_resolve_postgres_bin_dir") as resolver,
        ):
            with self.assertRaises(PostgresTestSupportError) as raised:
                PostgresTestCluster.start()

        resolver.assert_not_called()
        self.assertEqual(raised.exception.classification, "CONFIGURATION_OR_LOCALE")
        diagnostic = (
            raised.exception.execution_dir / "diagnostic.jsonl"
        ).read_text(encoding="utf-8")
        self.assertIn("fallback_attempted", diagnostic)
        self.assertIn("false", diagnostic)

    def test_configured_url_must_target_an_explicitly_isolated_database(self) -> None:
        with (
            patch.dict(
                os.environ,
                {"SGI_TEST_DATABASE_URL": "postgresql://user:secret@db.example/postgres"},
                clear=True,
            ),
            patch.object(postgres_support, "_probe_external_database") as probe,
        ):
            with self.assertRaises(PostgresTestSupportError) as raised:
                PostgresTestCluster.start()

        probe.assert_not_called()
        self.assertEqual(raised.exception.classification, "CONFIGURATION_OR_LOCALE")
        self.assertNotIn("secret", str(raised.exception))

    def test_command_evidence_captures_output_code_context_and_timestamps(self) -> None:
        execution_dir = self.artifacts_root / "command-evidence"
        execution_dir.mkdir(parents=True)
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = postgres_support._DiagnosticRecorder(diagnostic_path)
        executable = self.bin_dir / "pg_ctl.exe"
        completed = subprocess.CompletedProcess(
            args=[str(executable), "--version"],
            returncode=7,
            stdout="captured stdout\n",
            stderr="captured stderr\n",
        )

        with patch.object(subprocess, "run", return_value=completed):
            result = postgres_support._run_command(
                [str(executable), "--version"],
                phase="pg_ctl_version",
                recorder=recorder,
                execution_dir=execution_dir,
                server_log_path=execution_dir / "server.log",
                timeout_seconds=5,
                check=False,
            )

        self.assertEqual(result.exit_code, 7)
        self.assertEqual(result.stdout, "captured stdout\n")
        self.assertEqual(result.stderr, "captured stderr\n")
        datetime.fromisoformat(result.started_at_utc)
        datetime.fromisoformat(result.finished_at_utc)

        event = json.loads(diagnostic_path.read_text(encoding="utf-8"))
        self.assertEqual(event["command"], [str(executable), "--version"])
        self.assertEqual(event["resolved_executable"], str(executable.resolve()))
        self.assertEqual(event["exit_code"], 7)
        self.assertEqual(event["stdout"], "captured stdout\n")
        self.assertEqual(event["stderr"], "captured stderr\n")
        self.assertEqual(
            event["working_directory"],
            str(postgres_support.PROJECT_ROOT.resolve()),
        )
        self.assertEqual(event["server_log_path"], str(execution_dir / "server.log"))

    def test_direct_postgres_command_isolated_to_loopback_and_selected_port(self) -> None:
        data_dir = Path("F:/temporary/data")
        socket_dir = Path("F:/temporary/socket")
        with patch.object(postgres_support.os, "name", "posix"):
            command = postgres_support._postgres_direct_command(
                self.bin_dir,
                data_dir,
                55432,
                socket_dir,
            )

        self.assertEqual(
            command,
            [
                str((self.bin_dir / "postgres.exe").resolve()),
                "-D",
                str(data_dir),
                "-h",
                "127.0.0.1",
                "-p",
                "55432",
                "-k",
                str(socket_dir),
            ],
        )

    def test_pg_ctl_server_options_quote_windows_path_with_spaces_and_accents(self) -> None:
        socket_dir = Path(
            "F:/Faculdade/Iniciação de Pesquisa/SGI/var/test-postgres/socket"
        )
        with patch.object(postgres_support.os, "name", "posix"):
            options = postgres_support._pg_ctl_server_options(
                port=55432,
                socket_dir=socket_dir,
            )

        self.assertEqual(
            options,
            f'-p 55432 -h 127.0.0.1 -k "{socket_dir}"',
        )

    def test_pg_ctl_server_options_keep_simple_path_compatible(self) -> None:
        socket_dir = Path("/tmp/sgi-test/socket")
        with patch.object(postgres_support.os, "name", "posix"):
            options = postgres_support._pg_ctl_server_options(
                port=55433,
                socket_dir=socket_dir,
            )

        self.assertEqual(
            options,
            f'-p 55433 -h 127.0.0.1 -k "{socket_dir}"',
        )

    def test_windows_disables_unused_unix_socket_without_changing_tcp_isolation(self) -> None:
        socket_dir = Path(
            "F:/Faculdade/Iniciação de Pesquisa/SGI/var/test-postgres/socket"
        )
        with patch.object(postgres_support.os, "name", "nt"):
            options = postgres_support._pg_ctl_server_options(
                port=55434,
                socket_dir=socket_dir,
            )
            direct_arguments = postgres_support._postgres_socket_arguments(socket_dir)

        self.assertEqual(options, '-p 55434 -h 127.0.0.1 -k ""')
        self.assertEqual(direct_arguments, ["-k", ""])

    def test_data_directory_decoding_accepts_windows_ansi_path_with_accents(self) -> None:
        encoded_path = "F:\\Faculdade\\Iniciação de Pesquisa\\SGI\\var\\data"
        raw_path = encoded_path.encode("cp1252")
        with (
            patch.object(postgres_support.os, "name", "nt"),
            patch.object(
                postgres_support,
                "_decode_windows_ansi_path",
                side_effect=lambda value: value.decode("cp1252"),
            ) as ansi_decoder,
        ):
            decoded = postgres_support._decode_postgres_data_directory(
                raw_path.hex()
            )

        self.assertEqual(decoded, encoded_path)
        ansi_decoder.assert_called_once_with(raw_path)

    def test_data_directory_decoding_keeps_utf8_for_posix(self) -> None:
        encoded_path = "/tmp/Iniciação/sgi/data"
        with patch.object(postgres_support.os, "name", "posix"):
            decoded = postgres_support._decode_postgres_data_directory(
                encoded_path.encode("utf-8").hex()
            )

        self.assertEqual(decoded, encoded_path)

    def test_data_directory_decoding_keeps_utf8_for_windows(self) -> None:
        encoded_path = "F:\\temporary\\Iniciação\\sgi\\data"
        with (
            patch.object(postgres_support.os, "name", "nt"),
            patch.object(postgres_support, "_decode_windows_ansi_path") as ansi_decoder,
        ):
            decoded = postgres_support._decode_postgres_data_directory(
                encoded_path.encode("utf-8").hex()
            )

        self.assertEqual(decoded, encoded_path)
        ansi_decoder.assert_not_called()

    def test_data_directory_decoding_propagates_utf8_error_on_posix(self) -> None:
        raw_path = "F:\\Faculdade\\Iniciação\\sgi\\data".encode("cp1252")
        with (
            patch.object(postgres_support.os, "name", "posix"),
            patch.object(postgres_support, "_decode_windows_ansi_path") as ansi_decoder,
        ):
            with self.assertRaises(UnicodeDecodeError):
                postgres_support._decode_postgres_data_directory(raw_path.hex())

        ansi_decoder.assert_not_called()

    def test_restricted_pg_ctl_failure_requires_stable_error_codes(self) -> None:
        restricted = self._result(
            "pg_ctl_start",
            [str(self.bin_dir / "pg_ctl.exe"), "start"],
            exit_code=1,
            stderr=(
                "could not create restricted token: error code 87\n"
                "could not start server: error code 3"
            ),
            server_log_path=None,
        )
        port_failure = self._result(
            "pg_ctl_start",
            [str(self.bin_dir / "pg_ctl.exe"), "start"],
            exit_code=1,
            stderr="could not bind address: address already in use",
            server_log_path=None,
        )

        with patch.object(postgres_support.os, "name", "nt"):
            self.assertTrue(
                postgres_support._is_windows_restricted_pg_ctl_start_failure(
                    restricted,
                    server_log="",
                )
            )
            self.assertFalse(
                postgres_support._is_windows_restricted_pg_ctl_start_failure(
                    port_failure,
                    server_log="",
                )
            )

    def test_direct_postgres_readiness_executes_select_one(self) -> None:
        execution_dir = self.artifacts_root / "direct-readiness"
        execution_dir.mkdir(parents=True)
        server_log = execution_dir / "server.log"
        server_log.touch()
        stdout_path = execution_dir / "postgres.stdout.log"
        stdout_path.touch()
        recorder = postgres_support._DiagnosticRecorder(execution_dir / "diagnostic.jsonl")
        direct_process = postgres_support._DirectPostgresProcess(
            process=MagicMock(),
            stdout_handle=MagicMock(),
            stderr_handle=MagicMock(),
            stdout_path=stdout_path,
        )
        direct_process.process.pid = 4100
        direct_process.process.poll.return_value = None
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value.fetchone.return_value = (1,)

        with patch.object(psycopg, "connect", return_value=connection) as connect:
            postgres_support._wait_for_direct_postgres_ready(
                direct_process,
                admin_dsn="postgresql://sgi_test:redacted@127.0.0.1:55432/postgres",
                bin_dir=self.bin_dir,
                data_dir=execution_dir / "data",
                port=55432,
                socket_dir=execution_dir / "socket",
                recorder=recorder,
                execution_dir=execution_dir,
                server_log_path=server_log,
            )

        connect.assert_called_once()
        connection.cursor.return_value.__enter__.return_value.execute.assert_called_once_with(
            "SELECT 1"
        )

    def test_direct_postgres_readiness_reports_premature_exit_and_timeout(self) -> None:
        execution_dir = self.artifacts_root / "direct-readiness-failures"
        execution_dir.mkdir(parents=True)
        server_log = execution_dir / "server.log"
        server_log.write_text("fatal: startup failed\n", encoding="utf-8")
        stdout_path = execution_dir / "postgres.stdout.log"
        stdout_path.touch()
        recorder = postgres_support._DiagnosticRecorder(execution_dir / "diagnostic.jsonl")
        direct_process = postgres_support._DirectPostgresProcess(
            process=MagicMock(),
            stdout_handle=MagicMock(),
            stderr_handle=MagicMock(),
            stdout_path=stdout_path,
        )
        direct_process.process.pid = 4101
        direct_process.process.poll.return_value = 1

        with self.assertRaises(PostgresCommandError):
            postgres_support._wait_for_direct_postgres_ready(
                direct_process,
                admin_dsn="postgresql://sgi_test:redacted@127.0.0.1:55432/postgres",
                bin_dir=self.bin_dir,
                data_dir=execution_dir / "data",
                port=55432,
                socket_dir=execution_dir / "socket",
                recorder=recorder,
                execution_dir=execution_dir,
                server_log_path=server_log,
            )

        direct_process.process.poll.return_value = None
        with (
            patch.object(psycopg, "connect", side_effect=psycopg.OperationalError("not ready")),
            patch.object(postgres_support.time, "monotonic", side_effect=[0.0, 2.0]),
            patch.object(postgres_support.time, "sleep"),
        ):
            with self.assertRaises(PostgresCommandError) as raised:
                postgres_support._wait_for_direct_postgres_ready(
                    direct_process,
                    admin_dsn="postgresql://sgi_test:redacted@127.0.0.1:55432/postgres",
                    bin_dir=self.bin_dir,
                    data_dir=execution_dir / "data",
                    port=55432,
                    socket_dir=execution_dir / "socket",
                    recorder=recorder,
                    execution_dir=execution_dir,
                    server_log_path=server_log,
                    timeout_seconds=1,
                )
        self.assertEqual(raised.exception.classification, "TIMEOUT")

    def test_failed_temporary_start_preserves_data_logs_and_diagnostics(self) -> None:
        def controlled_command(command: list[str], **kwargs) -> CommandResult:
            phase = kwargs["phase"]
            execution_dir = kwargs["execution_dir"]
            server_log_path = kwargs["server_log_path"]
            if phase == "initdb":
                data_dir = Path(command[command.index("-D") + 1])
                (data_dir / "postgresql.conf").write_text(
                    "# retained test configuration\n",
                    encoding="utf-8",
                )
            if phase == "pg_ctl_start":
                server_log_path.write_text(
                    "could not create restricted token\n",
                    encoding="utf-8",
                )
                result = self._result(
                    phase,
                    command,
                    exit_code=1,
                    stderr="could not create restricted token: error code 87",
                    server_log_path=server_log_path,
                )
                raise PostgresCommandError(
                    result,
                    classification="PERMISSION_OR_SANDBOX",
                    execution_dir=execution_dir,
                )
            if phase == "failed_start_status":
                return self._result(
                    phase,
                    command,
                    exit_code=3,
                    server_log_path=server_log_path,
                )
            return self._result(
                phase,
                command,
                exit_code=0,
                server_log_path=server_log_path,
            )

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                postgres_support,
                "_resolve_postgres_bin_dir",
                return_value=self.bin_dir,
            ),
            patch.object(postgres_support, "_find_free_port", return_value=55432),
            patch.object(
                postgres_support,
                "_run_command",
                side_effect=controlled_command,
            ),
        ):
            with self.assertRaises(PostgresCommandError) as raised:
                PostgresTestCluster.start()

        execution_dir = raised.exception.execution_dir
        self.assertEqual(raised.exception.classification, "PERMISSION_OR_SANDBOX")
        self.assertTrue((execution_dir / "data").is_dir())
        self.assertTrue((execution_dir / "data" / "postgresql.conf").is_file())
        self.assertTrue((execution_dir / "server.log").is_file())
        self.assertTrue((execution_dir / "diagnostic.jsonl").is_file())

        diagnostic = (execution_dir / "diagnostic.jsonl").read_text(encoding="utf-8")
        self.assertIn("cluster_start_failed", diagnostic)
        self.assertIn("failed_start_recovery", diagnostic)
        self.assertIn("PERMISSION_OR_SANDBOX", diagnostic)
        self.assertIn('"data_preserved": true', diagnostic)

    def test_version_diagnostics_do_not_abort_after_the_first_failure(self) -> None:
        phases: list[str] = []

        def version_command(command: list[str], **kwargs) -> CommandResult:
            phase = kwargs["phase"]
            phases.append(phase)
            return self._result(
                phase,
                command,
                exit_code=(1 if phase == "pg_ctl_version" else 0),
                stderr=("version failed" if phase == "pg_ctl_version" else ""),
                server_log_path=kwargs["server_log_path"],
            )

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                postgres_support,
                "_resolve_postgres_bin_dir",
                return_value=self.bin_dir,
            ),
            patch.object(
                postgres_support,
                "_run_command",
                side_effect=version_command,
            ),
        ):
            with self.assertRaises(PostgresCommandError) as raised:
                PostgresTestCluster.start()

        self.assertEqual(phases, ["pg_ctl_version", "initdb_version"])
        self.assertEqual(raised.exception.classification, "VERSION")
        diagnostic = (
            raised.exception.execution_dir / "diagnostic.jsonl"
        ).read_text(encoding="utf-8")
        self.assertIn("version_diagnostics_completed", diagnostic)
        self.assertIn('"pg_ctl_exit_code": 1', diagnostic)
        self.assertIn('"initdb_exit_code": 0', diagnostic)

    def test_successful_stop_removes_only_data_and_preserves_evidence(self) -> None:
        connection = MagicMock()
        connection.__enter__.return_value = connection

        def successful_command(command: list[str], **kwargs) -> CommandResult:
            phase = kwargs["phase"]
            if phase == "initdb":
                self.assertTrue(any("--pwfile=" in argument for argument in command))
                self.assertIsNone(kwargs.get("stdin_text"))
                self.assertEqual(kwargs["env"]["PG_RESTRICT_EXEC"], "1")
                data_dir = Path(command[command.index("-D") + 1])
                (data_dir / "postgresql.conf").write_text(
                    "# temporary config\n",
                    encoding="utf-8",
                )
                connection.execute.return_value.fetchone.return_value = (
                    str(data_dir.resolve()).encode("utf-8").hex(),
                    "synthetic-system-identifier",
                )
            exit_code = 3 if phase == "post_stop_status" else 0
            return self._result(
                phase,
                command,
                exit_code=exit_code,
                server_log_path=kwargs["server_log_path"],
            )

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                postgres_support,
                "_resolve_postgres_bin_dir",
                return_value=self.bin_dir,
            ),
            patch.object(postgres_support, "_find_free_port", return_value=55433),
            patch.object(
                postgres_support,
                "_run_command",
                side_effect=successful_command,
            ),
            patch.object(postgres_support, "_create_temporary_test_database") as create_database,
            patch.object(postgres_support.psycopg, "connect", return_value=connection),
        ):
            cluster = PostgresTestCluster.start()
            password = cluster.dsn.split(":", 2)[2].split("@", 1)[0]
            self.assertTrue(cluster.data_dir and cluster.data_dir.is_dir())
            self.assertFalse((cluster.execution_dir / "initdb-password.txt").exists())
            self.assertNotIn(password, cluster.diagnostic_path.read_text(encoding="utf-8"))
            cluster.stop()

        create_database.assert_called_once()
        self.assertTrue(cluster.dsn.endswith("/sgi_test_runtime"))

        assert cluster.data_dir is not None
        assert cluster.server_log_path is not None
        self.assertFalse(cluster.data_dir.exists())
        self.assertTrue(cluster.execution_dir.is_dir())
        self.assertTrue(cluster.diagnostic_path.is_file())
        self.assertTrue(cluster.server_log_path.is_file())
        diagnostic = cluster.diagnostic_path.read_text(encoding="utf-8")
        self.assertIn("temporary_data_removed", diagnostic)
        self.assertIn("cluster_stopped", diagnostic)

    def test_restricted_pg_ctl_start_uses_direct_process_fallback(self) -> None:
        direct_process = MagicMock()
        direct_process.process.pid = 3210
        direct_process.process.returncode = 0
        direct_process.process.wait.return_value = 0
        phases: list[str] = []
        connection = MagicMock()
        connection.__enter__.return_value = connection

        def controlled_command(command: list[str], **kwargs) -> CommandResult:
            phase = kwargs["phase"]
            phases.append(phase)
            if phase == "initdb":
                data_dir = Path(command[command.index("-D") + 1])
                (data_dir / "postgresql.conf").write_text(
                    "# temporary config\n",
                    encoding="utf-8",
                )
                connection.execute.return_value.fetchone.return_value = (
                    str(data_dir.resolve()).encode("utf-8").hex(),
                    "synthetic-system-identifier",
                )
            if phase == "pg_ctl_start":
                result = self._result(
                    phase,
                    command,
                    exit_code=1,
                    stderr=(
                        "could not create restricted token: error code 87\n"
                        "could not start server: error code 3"
                    ),
                    server_log_path=kwargs["server_log_path"],
                )
                raise PostgresCommandError(
                    result,
                    classification="PERMISSION_OR_SANDBOX",
                    execution_dir=kwargs["execution_dir"],
                )
            if phase == "pg_ctl_start_fallback_status":
                return self._result(
                    phase,
                    command,
                    exit_code=3,
                    server_log_path=kwargs["server_log_path"],
                )
            exit_code = 3 if phase == "post_stop_status" else 0
            return self._result(
                phase,
                command,
                exit_code=exit_code,
                server_log_path=kwargs["server_log_path"],
            )

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                postgres_support,
                "_resolve_postgres_bin_dir",
                return_value=self.bin_dir,
            ),
            patch.object(postgres_support, "_find_free_port", return_value=55437),
            patch.object(
                postgres_support,
                "_run_command",
                side_effect=controlled_command,
            ),
            patch.object(
                postgres_support,
                "_start_direct_postgres",
                return_value=direct_process,
            ) as start_direct,
            patch.object(postgres_support, "_wait_for_direct_postgres_ready"),
            patch.object(postgres_support, "_create_temporary_test_database"),
            patch.object(postgres_support, "_close_direct_postgres_handles"),
            patch.object(postgres_support.psycopg, "connect", return_value=connection),
        ):
            cluster = PostgresTestCluster.start()
            cluster.stop()

        start_direct.assert_called_once()
        self.assertIn("pg_ctl_start", phases)
        self.assertIn("pg_ctl_start_fallback_status", phases)
        self.assertIn("pg_ctl_stop", phases)
        self.assertIsNone(cluster._direct_process)

    def test_failed_start_with_active_cluster_attempts_graceful_stop(self) -> None:
        execution_dir = self.artifacts_root / "active-after-failed-start"
        data_dir = execution_dir / "data"
        data_dir.mkdir(parents=True)
        server_log_path = execution_dir / "server.log"
        server_log_path.touch()
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = postgres_support._DiagnosticRecorder(diagnostic_path)
        phases: list[str] = []

        def recovery_command(command: list[str], **kwargs) -> CommandResult:
            phase = kwargs["phase"]
            phases.append(phase)
            return self._result(
                phase,
                command,
                exit_code=(3 if phase == "failed_start_post_stop_status" else 0),
                server_log_path=server_log_path,
            )

        with patch.object(
            postgres_support,
            "_run_command",
            side_effect=recovery_command,
        ):
            postgres_support._attempt_stop_after_failed_start(
                bin_dir=self.bin_dir,
                data_dir=data_dir,
                recorder=recorder,
                execution_dir=execution_dir,
                server_log_path=server_log_path,
            )

        self.assertEqual(
            phases,
            [
                "failed_start_status",
                "failed_start_graceful_stop",
                "failed_start_post_stop_status",
            ],
        )
        self.assertTrue(data_dir.is_dir())
        diagnostic = diagnostic_path.read_text(encoding="utf-8")
        self.assertIn('"cluster_active": true', diagnostic)
        self.assertIn('"graceful_stop_attempted": true', diagnostic)
        self.assertIn('"graceful_stop_confirmed": true', diagnostic)
        self.assertIn('"data_preserved": true', diagnostic)

    def test_command_timeout_is_recorded_and_classified(self) -> None:
        execution_dir = self.artifacts_root / "command-timeout"
        execution_dir.mkdir(parents=True)
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = postgres_support._DiagnosticRecorder(diagnostic_path)
        executable = self.bin_dir / "pg_ctl.exe"
        timeout = subprocess.TimeoutExpired(
            [str(executable), "start"],
            timeout=5,
            output="partial stdout",
            stderr="partial stderr",
        )

        with patch.object(subprocess, "run", side_effect=timeout):
            with self.assertRaises(PostgresCommandError) as raised:
                postgres_support._run_command(
                    [str(executable), "start"],
                    phase="pg_ctl_start",
                    recorder=recorder,
                    execution_dir=execution_dir,
                    server_log_path=execution_dir / "server.log",
                    timeout_seconds=5,
                )

        self.assertEqual(raised.exception.classification, "TIMEOUT")
        self.assertTrue(raised.exception.result.timed_out)
        self.assertEqual(raised.exception.result.stdout, "partial stdout")
        self.assertEqual(raised.exception.result.stderr, "partial stderr")
        event = json.loads(diagnostic_path.read_text(encoding="utf-8"))
        self.assertTrue(event["timed_out"])
        self.assertIsNone(event["exit_code"])

    def test_directory_or_acl_takes_precedence_over_generic_permission(self) -> None:
        result = self._result(
            "pg_ctl_start",
            [str(self.bin_dir / "pg_ctl.exe"), "start"],
            exit_code=1,
            stderr="permission denied while preparing the data directory",
            server_log_path=None,
        )

        classification = postgres_support._classify_command_failure(
            result,
            server_log="could not create directory: permission denied",
        )

        self.assertEqual(classification, "DIRECTORY_OR_ACL")

    def test_explicit_restricted_token_remains_permission_or_sandbox(self) -> None:
        result = self._result(
            "pg_ctl_start",
            [str(self.bin_dir / "pg_ctl.exe"), "start"],
            exit_code=1,
            stderr="could not create restricted token: error code 87",
            server_log_path=None,
        )

        classification = postgres_support._classify_command_failure(
            result,
            server_log="could not create directory: permission denied",
        )

        self.assertEqual(classification, "PERMISSION_OR_SANDBOX")

    def test_stop_failure_preserves_temporary_data(self) -> None:
        execution_dir = self.artifacts_root / "stop-failure"
        data_dir = execution_dir / "data"
        data_dir.mkdir(parents=True)
        server_log_path = execution_dir / "server.log"
        server_log_path.touch()
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = postgres_support._DiagnosticRecorder(diagnostic_path)
        cluster = PostgresTestCluster(
            execution_dir=execution_dir,
            mode="temporary",
            diagnostic_path=diagnostic_path,
            data_dir=data_dir,
            bin_dir=self.bin_dir,
            port=55434,
            user="sgi_test",
            server_log_path=server_log_path,
            _dsn="postgresql://sgi_test:redacted@127.0.0.1:55434/postgres",
            _recorder=recorder,
        )
        failed_stop = self._result(
            "pg_ctl_stop",
            [str(self.bin_dir / "pg_ctl.exe")],
            exit_code=1,
            stderr="stop failed",
            server_log_path=server_log_path,
        )

        with patch.object(postgres_support, "_run_command", return_value=failed_stop):
            with self.assertRaises(PostgresCommandError):
                cluster.stop()

        self.assertTrue(data_dir.is_dir())
        diagnostic = diagnostic_path.read_text(encoding="utf-8")
        self.assertIn("cluster_stop_failed", diagnostic)
        self.assertIn('"data_preserved": true', diagnostic)

    def test_post_stop_status_timeout_preserves_data_and_classifies_timeout(self) -> None:
        execution_dir = self.artifacts_root / "post-stop-timeout"
        data_dir = execution_dir / "data"
        data_dir.mkdir(parents=True)
        server_log_path = execution_dir / "server.log"
        server_log_path.touch()
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = postgres_support._DiagnosticRecorder(diagnostic_path)
        cluster = PostgresTestCluster(
            execution_dir=execution_dir,
            mode="temporary",
            diagnostic_path=diagnostic_path,
            data_dir=data_dir,
            bin_dir=self.bin_dir,
            port=55435,
            user="sgi_test",
            server_log_path=server_log_path,
            _dsn="postgresql://sgi_test:redacted@127.0.0.1:55435/postgres",
            _recorder=recorder,
        )
        stop_result = self._result(
            "pg_ctl_stop",
            [str(self.bin_dir / "pg_ctl.exe")],
            exit_code=0,
            server_log_path=server_log_path,
        )
        status_timeout = CommandResult(
            phase="post_stop_status",
            command=(str(self.bin_dir / "pg_ctl.exe"), "status"),
            working_directory=str(postgres_support.PROJECT_ROOT.resolve()),
            resolved_executable=str((self.bin_dir / "pg_ctl.exe").resolve()),
            exit_code=None,
            stdout="",
            stderr="",
            started_at_utc=datetime.now().astimezone().isoformat(),
            finished_at_utc=datetime.now().astimezone().isoformat(),
            server_log_path=str(server_log_path),
            timed_out=True,
        )

        with patch.object(
            postgres_support,
            "_run_command",
            side_effect=[stop_result, status_timeout],
        ):
            with self.assertRaises(PostgresTestSupportError) as raised:
                cluster.stop()

        self.assertEqual(raised.exception.classification, "TIMEOUT")
        self.assertTrue(data_dir.is_dir())
        diagnostic = diagnostic_path.read_text(encoding="utf-8")
        self.assertIn("post_stop_state_uncertain", diagnostic)
        self.assertIn('"classification": "TIMEOUT"', diagnostic)

    def test_cleanup_rejects_paths_outside_expected_execution_data_directory(self) -> None:
        self.artifacts_root.mkdir(parents=True)
        outside = Path(self.temporary_directory.name) / "outside" / "data"
        outside.mkdir(parents=True)
        unexpected_inside = self.artifacts_root / "data"
        unexpected_inside.mkdir()

        for unsafe_path in (outside, self.artifacts_root, unexpected_inside):
            with self.subTest(path=unsafe_path):
                with self.assertRaises(PostgresTestSupportError) as raised:
                    postgres_support._validate_cleanup_data_dir(unsafe_path)
                self.assertEqual(
                    raised.exception.classification,
                    "DIRECTORY_OR_ACL",
                )

    def test_credential_is_scrubbed_even_when_file_removal_fails(self) -> None:
        execution_dir = self.artifacts_root / "credential-removal-failure"
        execution_dir.mkdir(parents=True)
        credential_path = execution_dir / "initdb-password.txt"
        credential_path.write_text("temporary-secret\n", encoding="utf-8")
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = postgres_support._DiagnosticRecorder(
            diagnostic_path,
            secrets=("temporary-secret",),
        )
        original_unlink = Path.unlink

        def failing_unlink(path: Path, *args, **kwargs) -> None:
            if path == credential_path:
                raise PermissionError("controlled removal failure")
            original_unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", new=failing_unlink):
            with self.assertRaises(PostgresTestSupportError) as raised:
                postgres_support._scrub_and_remove_temporary_credential(
                    credential_path,
                    recorder=recorder,
                    execution_dir=execution_dir,
                )

        self.assertEqual(raised.exception.classification, "DIRECTORY_OR_ACL")
        self.assertTrue(credential_path.is_file())
        self.assertEqual(credential_path.read_bytes(), b"")
        diagnostic = diagnostic_path.read_text(encoding="utf-8")
        self.assertNotIn("temporary-secret", diagnostic)
        self.assertIn('"credential_scrubbed": true', diagnostic)
        self.assertIn('"credential_may_remain": false', diagnostic)
        credential_path.unlink()

    def test_data_cleanup_failure_is_structured_and_does_not_escape_root(self) -> None:
        execution_dir = self.artifacts_root / "cleanup-failure"
        data_dir = execution_dir / "data"
        data_dir.mkdir(parents=True)
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = postgres_support._DiagnosticRecorder(diagnostic_path)

        with (
            patch.object(
                postgres_support.shutil,
                "rmtree",
                side_effect=PermissionError(13, "controlled cleanup failure"),
            ) as remove_tree,
            patch.object(postgres_support.time, "sleep") as retry_sleep,
        ):
            with self.assertRaises(PostgresTestSupportError) as raised:
                postgres_support._remove_data_dir_after_safe_stop(
                    data_dir,
                    recorder=recorder,
                )

        self.assertEqual(raised.exception.classification, "DIRECTORY_OR_ACL")
        self.assertEqual(remove_tree.call_count, 3)
        self.assertEqual(retry_sleep.call_count, 2)
        self.assertTrue(data_dir.is_dir())
        diagnostic = diagnostic_path.read_text(encoding="utf-8")
        self.assertIn("temporary_data_cleanup_failed", diagnostic)
        self.assertIn('"max_attempts": 3', diagnostic)
        self.assertIn('"data_may_be_partially_preserved": true', diagnostic)

    def test_data_cleanup_retries_transient_access_denied_then_succeeds(self) -> None:
        execution_dir = self.artifacts_root / "cleanup-transient-access-denied"
        data_dir = execution_dir / "data"
        data_dir.mkdir(parents=True)
        (data_dir / "postgresql.conf").write_text("# fixture\n", encoding="utf-8")
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = postgres_support._DiagnosticRecorder(diagnostic_path)
        original_rmtree = shutil.rmtree
        attempts = 0

        def transient_access_denied(path: Path, *args, **kwargs) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                exc = PermissionError(13, "controlled transient access denial", path)
                exc.winerror = 5
                raise exc
            original_rmtree(path, *args, **kwargs)

        with (
            patch.object(
                postgres_support.shutil,
                "rmtree",
                side_effect=transient_access_denied,
            ),
            patch.object(postgres_support.time, "sleep") as retry_sleep,
        ):
            postgres_support._remove_data_dir_after_safe_stop(
                data_dir,
                recorder=recorder,
            )

        self.assertEqual(attempts, 2)
        retry_sleep.assert_called_once_with(
            postgres_support.CLEANUP_RETRY_DELAYS_SECONDS[0]
        )
        self.assertFalse(data_dir.exists())
        diagnostic = diagnostic_path.read_text(encoding="utf-8")
        self.assertIn("temporary_data_cleanup_retry_scheduled", diagnostic)
        self.assertIn('"attempts": 2', diagnostic)
        self.assertIn("temporary_data_removed", diagnostic)

    @unittest.skipUnless(os.name == "nt", "Windows ReadOnly semantics only")
    def test_readonly_remediation_rejects_path_outside_validated_root(self) -> None:
        execution_dir = self.artifacts_root / "cleanup-remediation-boundary"
        data_dir = execution_dir / "data"
        data_dir.mkdir(parents=True)
        outside_file = self.artifacts_root / "outside.txt"
        outside_file.write_text("preserve\n", encoding="utf-8")
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = postgres_support._DiagnosticRecorder(diagnostic_path)
        handler = postgres_support._build_readonly_cleanup_handler(
            data_dir.resolve(),
            recorder,
        )
        access_denied = PermissionError(13, "controlled access denial", outside_file)
        access_denied.winerror = 5

        with self.assertRaises(PermissionError):
            handler(
                Path.unlink,
                str(outside_file),
                (PermissionError, access_denied, None),
            )

        self.assertTrue(outside_file.is_file())
        diagnostic = diagnostic_path.read_text(encoding="utf-8")
        self.assertIn("temporary_data_cleanup_remediation_rejected", diagnostic)
        self.assertIn("failing_path_outside_validated_data_directory", diagnostic)

    @unittest.skipUnless(os.name == "nt", "Windows ReadOnly semantics only")
    def test_data_cleanup_remediates_readonly_file_on_windows(self) -> None:
        execution_dir = self.artifacts_root / "cleanup-readonly"
        data_dir = execution_dir / "data"
        data_dir.mkdir(parents=True)
        readonly_file = data_dir / "postgresql.conf"
        readonly_file.write_text("# fixture\n", encoding="utf-8")
        readonly_file.chmod(stat.S_IREAD)
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = postgres_support._DiagnosticRecorder(diagnostic_path)

        try:
            postgres_support._remove_data_dir_after_safe_stop(
                data_dir,
                recorder=recorder,
            )
        finally:
            if readonly_file.exists():
                readonly_file.chmod(stat.S_IWRITE)
            if data_dir.exists():
                shutil.rmtree(data_dir)

        self.assertFalse(data_dir.exists())
        diagnostic = diagnostic_path.read_text(encoding="utf-8")
        self.assertIn("temporary_data_cleanup_readonly_remediated", diagnostic)
        self.assertIn("temporary_data_removed", diagnostic)

    def test_cleanup_can_be_retried_without_stopping_server_twice(self) -> None:
        execution_dir = self.artifacts_root / "cleanup-retry"
        data_dir = execution_dir / "data"
        data_dir.mkdir(parents=True)
        server_log_path = execution_dir / "server.log"
        server_log_path.touch()
        diagnostic_path = execution_dir / "diagnostic.jsonl"
        recorder = postgres_support._DiagnosticRecorder(diagnostic_path)
        cluster = PostgresTestCluster(
            execution_dir=execution_dir,
            mode="temporary",
            diagnostic_path=diagnostic_path,
            data_dir=data_dir,
            bin_dir=self.bin_dir,
            port=55436,
            user="sgi_test",
            server_log_path=server_log_path,
            _dsn="postgresql://sgi_test:redacted@127.0.0.1:55436/postgres",
            _recorder=recorder,
        )
        stop_result = self._result(
            "pg_ctl_stop",
            [str(self.bin_dir / "pg_ctl.exe")],
            exit_code=0,
            server_log_path=server_log_path,
        )
        stopped_status = self._result(
            "post_stop_status",
            [str(self.bin_dir / "pg_ctl.exe")],
            exit_code=3,
            server_log_path=server_log_path,
        )

        with (
            patch.object(
                postgres_support,
                "_run_command",
                side_effect=[stop_result, stopped_status],
            ),
            patch.object(
                postgres_support.shutil,
                "rmtree",
                side_effect=PermissionError("controlled first cleanup failure"),
            ),
        ):
            with self.assertRaises(PostgresTestSupportError):
                cluster.stop()

        self.assertTrue(cluster._server_stopped)
        self.assertTrue(data_dir.is_dir())

        with patch.object(postgres_support, "_run_command") as command_runner:
            cluster.stop()

        command_runner.assert_not_called()
        self.assertFalse(data_dir.exists())
        diagnostic = diagnostic_path.read_text(encoding="utf-8")
        self.assertIn("postgres_stop_skipped", diagnostic)
        self.assertIn('"cleanup_retry": true', diagnostic)
        self.assertIn("cluster_stopped", diagnostic)

    def _result(
        self,
        phase: str,
        command: list[str],
        *,
        exit_code: int,
        stdout: str = "",
        stderr: str = "",
        server_log_path: Path | None,
    ) -> CommandResult:
        now = datetime.now().astimezone().isoformat()
        return CommandResult(
            phase=phase,
            command=tuple(command),
            working_directory=str(postgres_support.PROJECT_ROOT.resolve()),
            resolved_executable=str(Path(command[0]).resolve()),
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            started_at_utc=now,
            finished_at_utc=now,
            server_log_path=(str(server_log_path) if server_log_path else None),
        )


if __name__ == "__main__":
    unittest.main()
