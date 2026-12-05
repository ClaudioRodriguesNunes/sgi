from __future__ import annotations

import sys
from getpass import getpass
from pathlib import Path
from typing import Callable

import psycopg


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.domain.accounts import DuplicateEmailError  # noqa: E402
from backend.app.domain.security import PasswordPolicyError  # noqa: E402
from backend.app.infrastructure.settings import get_database_dsn  # noqa: E402
from backend.app.services.admin_bootstrap import (  # noqa: E402
    AdministratorAlreadyExistsError,
    BootstrapAdminCommand,
    build_postgres_admin_bootstrap_service,
)
from backend.app.services.local_identity import InvalidEmailError  # noqa: E402


class AdminBootstrapInputError(ValueError):
    """Raised when terminal input is incomplete or inconsistent."""


class AdminBootstrapPasswordMismatchError(AdminBootstrapInputError):
    """Raised when the password confirmation does not match."""


def read_bootstrap_admin_command(
    *,
    input_reader: Callable[[str], str] = input,
    password_reader: Callable[[str], str] = getpass,
) -> BootstrapAdminCommand:
    name = _read_required_text(input_reader, "Nome: ", "Name cannot be empty.")
    email = _read_required_text(input_reader, "E-mail: ", "Email cannot be empty.")
    password = password_reader("Senha: ")
    password_confirmation = password_reader("Confirmacao de senha: ")

    if not password:
        raise AdminBootstrapInputError("Password cannot be empty.")
    if not password_confirmation:
        raise AdminBootstrapInputError("Password confirmation cannot be empty.")
    if password != password_confirmation:
        raise AdminBootstrapPasswordMismatchError(
            "Password and confirmation do not match."
        )

    return BootstrapAdminCommand(
        name=name,
        email=email,
        plain_password=password,
    )


def _read_required_text(
    input_reader: Callable[[str], str],
    prompt: str,
    error_message: str,
) -> str:
    value = input_reader(prompt).strip()
    if not value:
        raise AdminBootstrapInputError(error_message)
    return value


def main() -> int:
    try:
        dsn = get_database_dsn()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    try:
        service = build_postgres_admin_bootstrap_service(dsn)
    except psycopg.Error:
        print(
            "Could not connect to PostgreSQL using the configured database URL.",
            file=sys.stderr,
        )
        return 2

    try:
        command = read_bootstrap_admin_command()
        account = service.bootstrap_first_administrator(command)
    except (
        AdminBootstrapInputError,
        AdministratorAlreadyExistsError,
        DuplicateEmailError,
        InvalidEmailError,
        PasswordPolicyError,
        ValueError,
    ) as exc:
        print(f"Bootstrap refused: {exc}", file=sys.stderr)
        return 1
    except psycopg.Error:
        print(
            "Bootstrap failed while writing to PostgreSQL. No credential details were printed.",
            file=sys.stderr,
        )
        return 2

    print("Administrador inicial criado com sucesso.")
    print(f"E-mail: {account.email}")
    print("Perfil: ADMINISTRADOR")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
