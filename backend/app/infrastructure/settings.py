from __future__ import annotations

import ipaddress
import os
import re
from secrets import token_urlsafe
from pathlib import Path

from backend.app.domain.certificates import CERTIFICATE_FILE_MAX_BYTES


LOCAL_ENVIRONMENTS = {"local", "development", "dev", "test"}
_LOCAL_SESSION_SECRET = token_urlsafe(32)


def get_database_dsn() -> str:
    dsn = os.getenv("SGI_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not dsn:
        raise RuntimeError(
            "Set SGI_DATABASE_URL or DATABASE_URL to a PostgreSQL connection string "
            "before starting the SGI backend."
        )
    return dsn


def get_database_schema() -> str:
    schema = os.getenv("SGI_DATABASE_SCHEMA", "public").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema):
        raise RuntimeError("SGI_DATABASE_SCHEMA must be a valid PostgreSQL identifier.")
    return schema


def get_runtime_environment() -> str:
    return (os.getenv("SGI_ENVIRONMENT") or os.getenv("ENVIRONMENT") or "local").lower()


def is_local_environment() -> bool:
    return get_runtime_environment() in LOCAL_ENVIRONMENTS


def get_session_secret() -> str:
    configured_secret = os.getenv("SGI_SESSION_SECRET")
    if configured_secret:
        return configured_secret
    if is_local_environment():
        return _LOCAL_SESSION_SECRET
    raise RuntimeError(
        "Set SGI_SESSION_SECRET before starting the SGI backend outside local/test "
        "environments."
    )


def _read_bool_env(name: str) -> bool | None:
    value = os.getenv(name)
    if value is None:
        return None
    return value.strip().lower() in {"1", "true", "yes", "on"}


def get_session_cookie_secure() -> bool:
    configured_value = _read_bool_env("SGI_SESSION_COOKIE_SECURE")
    if configured_value is not None:
        return configured_value
    return not is_local_environment()


def get_password_recovery_public_base_url() -> str:
    configured_url = os.getenv("SGI_PUBLIC_FRONTEND_URL")
    if configured_url:
        return configured_url.rstrip("/")
    if is_local_environment():
        return "http://localhost:3000"
    raise RuntimeError(
        "Set SGI_PUBLIC_FRONTEND_URL before starting password recovery "
        "outside local/test environments."
    )


def get_password_recovery_token_ttl_seconds() -> int:
    return int(os.getenv("SGI_PASSWORD_RECOVERY_TOKEN_TTL_SECONDS") or str(30 * 60))


def get_smtp_settings() -> dict[str, object] | None:
    host = os.getenv("SGI_RECOVERY_SMTP_HOST")
    if not host:
        return None
    return {
        "host": host,
        "port": int(os.getenv("SGI_RECOVERY_SMTP_PORT") or "587"),
        "sender_email": os.getenv("SGI_RECOVERY_EMAIL_FROM") or "nao-responda@sgi.local",
        "username": os.getenv("SGI_RECOVERY_SMTP_USERNAME"),
        "password": os.getenv("SGI_RECOVERY_SMTP_PASSWORD"),
        "use_tls": _read_bool_env("SGI_RECOVERY_SMTP_TLS") is not False,
    }


def get_academic_smtp_settings() -> dict[str, object] | None:
    """Return sandbox-only academic SMTP settings without reusing recovery SMTP."""
    host = os.getenv("SGI_ACADEMIC_SMTP_HOST")
    if not host:
        return None
    username = os.getenv("SGI_ACADEMIC_SMTP_USERNAME")
    password = os.getenv("SGI_ACADEMIC_SMTP_PASSWORD")
    if not username or not password:
        raise RuntimeError(
            "Academic SMTP username and password must be configured outside the repository."
        )
    return {
        "host": host,
        "port": int(os.getenv("SGI_ACADEMIC_SMTP_PORT") or "2525"),
        "sender_email": os.getenv("SGI_ACADEMIC_EMAIL_FROM") or "no-reply@sgi.test",
        "username": username,
        "password": password,
        "timeout_seconds": int(
            os.getenv("SGI_ACADEMIC_SMTP_TIMEOUT_SECONDS") or "600"
        ),
        "require_tls": True,
        "require_auth": True,
    }


def get_identity_environment_id() -> str:
    return os.getenv("SGI_IDENTITY_ENVIRONMENT_ID") or get_runtime_environment()


def get_identity_release_id() -> str:
    value = os.getenv("SGI_IDENTITY_RELEASE_ID")
    if value:
        return value
    if is_local_environment():
        return "local-development"
    raise RuntimeError("Set SGI_IDENTITY_RELEASE_ID outside local/test environments.")


def get_identity_origin_secret() -> str:
    return os.getenv("SGI_IDENTITY_ORIGIN_SECRET") or get_session_secret()


def get_identity_trusted_proxies() -> frozenset[str]:
    raw = os.getenv("SGI_IDENTITY_TRUSTED_PROXIES", "")
    trusted: set[str] = set()
    for item in raw.split(","):
        candidate = item.strip()
        if not candidate:
            continue
        try:
            trusted.add(str(ipaddress.ip_address(candidate)))
        except ValueError as exc:
            raise RuntimeError(
                "SGI_IDENTITY_TRUSTED_PROXIES must contain only IP addresses."
            ) from exc
    return frozenset(trusted)


def get_identity_smtp_settings() -> dict[str, object] | None:
    host = os.getenv("SGI_IDENTITY_SMTP_HOST")
    if not host:
        return None
    return {
        "host": host,
        "port": int(os.getenv("SGI_IDENTITY_SMTP_PORT") or "587"),
        "sender_email": os.getenv("SGI_IDENTITY_EMAIL_FROM") or "no-reply@sgi.test",
        "public_base_url": get_password_recovery_public_base_url(),
        "username": os.getenv("SGI_IDENTITY_SMTP_USERNAME"),
        "password": os.getenv("SGI_IDENTITY_SMTP_PASSWORD"),
        "use_tls": _read_bool_env("SGI_IDENTITY_SMTP_TLS") is not False,
    }


def get_certificate_upload_dir() -> Path:
    configured_path = os.getenv("SGI_CERTIFICATE_UPLOAD_DIR")
    if configured_path:
        return Path(configured_path)
    return Path("var") / "sgi" / "certificate_uploads"


def get_report_artifact_dir() -> Path:
    configured_path = os.getenv("SGI_REPORT_ARTIFACT_DIR")
    if configured_path:
        return Path(configured_path)
    return Path("var") / "sgi" / "report_artifacts"


def get_recovery_backup_dir() -> Path:
    configured_path = os.getenv("SGI_RECOVERY_BACKUP_DIR")
    if configured_path:
        return Path(configured_path)
    return Path("var") / "sgi" / "recovery_backups"


def get_recovery_pg_dump_command() -> str | None:
    value = os.getenv("SGI_RECOVERY_PG_DUMP")
    return value.strip() if value and value.strip() else None


def get_recovery_pg_restore_command() -> str | None:
    value = os.getenv("SGI_RECOVERY_PG_RESTORE")
    return value.strip() if value and value.strip() else None


def get_certificate_upload_max_bytes() -> int:
    configured = int(
        os.getenv("SGI_CERTIFICATE_UPLOAD_MAX_BYTES")
        or str(CERTIFICATE_FILE_MAX_BYTES)
    )
    if configured != CERTIFICATE_FILE_MAX_BYTES:
        raise RuntimeError(
            "SGI_CERTIFICATE_UPLOAD_MAX_BYTES must be exactly 2000000 bytes."
        )
    return configured


def get_certificate_upload_read_timeout_seconds() -> float:
    configured = float(os.getenv("SGI_CERTIFICATE_UPLOAD_READ_TIMEOUT_SECONDS") or "10")
    if configured <= 0:
        raise RuntimeError(
            "SGI_CERTIFICATE_UPLOAD_READ_TIMEOUT_SECONDS must be greater than zero."
        )
    return configured


def get_certificate_ocr_settings() -> dict[str, object]:
    enabled = _read_bool_env("SGI_CERTIFICATE_OCR_ENABLED") is True
    executable = os.getenv("SGI_TESSERACT_EXECUTABLE")
    model = os.getenv("SGI_TESSERACT_POR_MODEL")
    temp_root = os.getenv("SGI_OCR_TEMP_DIR")
    return {
        "enabled": enabled,
        "executable": Path(executable) if executable else None,
        "model": Path(model) if model else None,
        "temp_root": Path(temp_root) if temp_root else None,
    }
