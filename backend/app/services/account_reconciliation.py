"""Local, auditable account-reconciliation procedure for P08.

The procedure deliberately works with the schema already shipped by SGI.  It
does not create a history table, does not infer authorization from default
counts, and never mutates a target until an approved, fingerprinted plan is
validated inside a transaction.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from dataclasses import dataclass
import hashlib
import ipaddress
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlparse
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from backend.app.domain.audit import AuditActor
from backend.app.domain.authorization import (
    CONDITIONAL_CAPABILITIES_BY_PROFILE,
    DEFAULT_CAPABILITIES_BY_PROFILE,
    RESERVED_CAPABILITIES,
    Capability,
    capability_dependencies,
    capability_grant_class,
    is_capability_compatible,
)
from backend.app.infrastructure.audit_repositories import PostgresAuditEventRepository
from backend.app.services.audit import AuditService, RecordAuditEventCommand
from backend.app.domain.accounts import UserProfile
from backend.migrations.schema_guard import (
    EXPECTED_SCHEMA_VERSION,
    fingerprint_digest,
    fingerprint_payload,
    inspect_schema,
)


PLAN_FORMAT = "sgi-p08-reconciliation-plan-v1"
POLICY_ID = "P08-F07-T15-G10-v1.5"
SAFE_TARGET_PREFIXES = ("sgi_test_", "sgi_e2e_")
SAFE_TARGET_HOSTS = {"localhost", "127.0.0.1", "::1"}
OPERATIONAL_POSTGRES_PORTS = frozenset({5432, 5433})
HISTORICAL_BASELINE_ACTION = "CAPABILITY_HISTORICAL_BASELINE"
TARGET_OVERRIDE_QUERY_KEYS = frozenset(
    {
        "host",
        "hostaddr",
        "port",
        "dbname",
        "database",
        "user",
        "service",
        "options",
        "target_session_attrs",
        "load_balance_hosts",
    }
)


@dataclass(frozen=True, slots=True)
class IsolatedTargetAuthorization:
    """Explicit, non-secret authorization issued by ``PostgresTestCluster``."""

    authorization_id: str
    cluster_id: str
    mode: str
    host: str
    port: int
    database_name: str
    user: str
    data_dir: str
    marker_path: str
    cluster_system_identifier: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "authorization_id": self.authorization_id,
            "cluster_id": self.cluster_id,
            "mode": self.mode,
            "host": self.host,
            "port": self.port,
            "database_name": self.database_name,
            "user": self.user,
            "data_dir": self.data_dir,
            "marker_path": self.marker_path,
            "cluster_system_identifier": self.cluster_system_identifier,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "IsolatedTargetAuthorization":
        if not isinstance(value, dict):
            raise ReconciliationError("Isolated target authorization must be an object.")
        required = {
            "authorization_id", "cluster_id", "mode", "host", "port",
            "database_name", "user", "data_dir", "marker_path",
            "cluster_system_identifier",
        }
        if set(value) != required:
            raise ReconciliationError("Isolated target authorization is incomplete.")
        try:
            return cls(
                authorization_id=str(value["authorization_id"]),
                cluster_id=str(value["cluster_id"]),
                mode=str(value["mode"]),
                host=str(value["host"]),
                port=int(value["port"]),
                database_name=str(value["database_name"]),
                user=str(value["user"]),
                data_dir=str(value["data_dir"]),
                marker_path=str(value["marker_path"]),
                cluster_system_identifier=str(value["cluster_system_identifier"]),
            )
        except (TypeError, ValueError) as exc:
            raise ReconciliationError("Isolated target authorization has invalid fields.") from exc


class ReconciliationError(RuntimeError):
    """Raised when a plan or target cannot be handled safely."""


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    return str(value)


def _safe_identifier(value: str, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReconciliationError(f"{field} is required.")
    normalized = value.strip()
    if len(normalized) > 120 or any(char in normalized for char in ";\r\n"):
        raise ReconciliationError(f"{field} contains an invalid identifier.")
    return normalized


def _normalized_data_directory(value: str, *, field: str) -> str:
    """Normalize a PostgreSQL data directory without weakening its identity."""
    if not isinstance(value, str) or not value.strip():
        raise ReconciliationError(f"{field} is required.")
    try:
        return os.path.normcase(str(Path(value).expanduser().resolve(strict=False)))
    except (OSError, RuntimeError, ValueError) as exc:
        raise ReconciliationError(f"{field} is not a valid data directory.") from exc


def _decode_postgres_path_hex(value: Any) -> str:
    try:
        raw = bytes.fromhex(str(value or ""))
        # PostgreSQL clusters created by the test support use UTF-8. Windows
        # servers may expose a native path through the active code page.
        encodings = ("mbcs", "utf-8") if os.name == "nt" else ("utf-8",)
        for encoding in encodings:
            try:
                return raw.decode(encoding)
            except (LookupError, UnicodeDecodeError):
                continue
        raise UnicodeDecodeError("postgres-data-directory", raw, 0, len(raw), "invalid path encoding")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ReconciliationError(
            "Effective PostgreSQL data directory could not be decoded safely."
        ) from exc


def _normalized_server_address(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return str(ipaddress.ip_interface(str(value)).ip)
    except ValueError as exc:
        raise ReconciliationError("Effective PostgreSQL server address is invalid.") from exc


def _parse_target_dsn(dsn: str) -> tuple[str, int, str | None, str]:
    if not isinstance(dsn, str) or not dsn.strip():
        raise ReconciliationError("A PostgreSQL target must be supplied in-process.")
    parsed = urlparse(dsn)
    if parsed.scheme not in {"postgresql", "postgres"}:
        raise ReconciliationError("Target must be a PostgreSQL URL.")
    query_keys = {key.lower() for key, _ in parse_qsl(parsed.query, keep_blank_values=True)}
    overridden = sorted(query_keys.intersection(TARGET_OVERRIDE_QUERY_KEYS))
    if overridden:
        raise ReconciliationError(
            "Target URL contains PostgreSQL parameters that can change the effective target: "
            + ", ".join(overridden)
        )
    host = (parsed.hostname or "").lower()
    database = unquote(parsed.path.lstrip("/"))
    try:
        port = parsed.port or 5432
    except ValueError as exc:
        raise ReconciliationError("Target port is invalid.") from exc
    role = unquote(parsed.username) if parsed.username else None
    return host, port, role, database


def load_isolated_target_authorization(
    path: str | Path,
) -> IsolatedTargetAuthorization:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReconciliationError(
            "Isolated target authorization could not be read as JSON."
        ) from exc
    return IsolatedTargetAuthorization.from_dict(payload)


def _validate_authorization_descriptor(
    authorization: IsolatedTargetAuthorization | None,
) -> IsolatedTargetAuthorization:
    if not isinstance(authorization, IsolatedTargetAuthorization):
        raise ReconciliationError(
            "An explicit disposable PostgreSQL cluster authorization is required."
        )
    if authorization.mode != "temporary":
        raise ReconciliationError("Only a temporary disposable cluster may be authorized.")
    if authorization.authorization_id != f"sgi-test-cluster:{authorization.cluster_id}":
        raise ReconciliationError("Disposable cluster authorization identity is invalid.")
    if authorization.host not in SAFE_TARGET_HOSTS:
        raise ReconciliationError("Authorized cluster host is not loopback.")
    if authorization.port in OPERATIONAL_POSTGRES_PORTS:
        raise ReconciliationError("Operational PostgreSQL ports are not authorized for P08.")
    if not authorization.database_name.startswith(SAFE_TARGET_PREFIXES):
        raise ReconciliationError("Authorized cluster database is not synthetic.")
    _safe_identifier(authorization.cluster_id, field="authorization.cluster_id")
    _safe_identifier(authorization.user, field="authorization.user")
    _safe_identifier(
        authorization.cluster_system_identifier,
        field="authorization.cluster_system_identifier",
    )
    data_dir = Path(authorization.data_dir).resolve()
    marker_path = Path(authorization.marker_path).resolve()
    cluster_root = (Path(__file__).resolve().parents[3] / "var" / "test-postgres").resolve()
    try:
        relative = data_dir.relative_to(cluster_root)
    except ValueError as exc:
        raise ReconciliationError("Authorized data directory is outside the test-cluster root.") from exc
    if (
        len(relative.parts) != 2
        or relative.parts[0] != authorization.cluster_id
        or relative.parts[1] != "data"
    ):
        raise ReconciliationError(
            "Authorized data directory is not a disposable cluster data directory."
        )
    if marker_path != data_dir.parent / "authorization.json":
        raise ReconciliationError("Authorized cluster marker path is invalid.")
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReconciliationError("Authorized disposable cluster marker is unavailable.") from exc
    if marker != authorization.as_dict():
        raise ReconciliationError(
            "Disposable cluster authorization marker diverges from the supplied authorization."
        )
    return authorization


def validate_isolated_target(
    dsn: str,
    *,
    environment: str,
    schema: str = "public",
    authorization: IsolatedTargetAuthorization | None = None,
) -> dict[str, Any]:
    """Validate the target before opening a PostgreSQL connection.

    This is only the pre-connection gate.  The returned descriptor is completed
    with live PostgreSQL identity by ``_inspect_target_connection`` and is then
    stored in the plan.  The distinction prevents a database with an allowed
    name from being mistaken for the authorized instance.
    """
    if environment != "local-isolated":
        raise ReconciliationError(
            "P08 application is restricted to environment=local-isolated."
        )
    authorization = _validate_authorization_descriptor(authorization)
    schema = _safe_identifier(schema, field="schema")
    host, port, role, database = _parse_target_dsn(dsn)
    if host not in SAFE_TARGET_HOSTS:
        raise ReconciliationError("Target host is not a loopback host.")
    if port in OPERATIONAL_POSTGRES_PORTS:
        raise ReconciliationError("Operational PostgreSQL ports are not authorized for P08.")
    if not database.startswith(SAFE_TARGET_PREFIXES):
        raise ReconciliationError(
            "Target database must be named sgi_test_* or sgi_e2e_*."
        )
    if (host, port, role, database) != (
        authorization.host,
        authorization.port,
        authorization.user,
        authorization.database_name,
    ):
        raise ReconciliationError(
            "DSN target diverges from the explicitly authorized disposable cluster."
        )
    return {
        "environment": environment,
        "host": host,
        "port": port,
        "connection_role": role,
        "host_class": "LOOPBACK",
        "database_class": "ISOLATED_SYNTHETIC_NAME",
        "database_name": database,
        "schema": schema,
    }


def _inspect_target_connection(
    connection: psycopg.Connection[dict[str, Any]],
    preliminary: dict[str, Any],
    authorization: IsolatedTargetAuthorization,
) -> dict[str, Any]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT current_database() AS database_name,
                   (SELECT oid::text FROM pg_database WHERE datname = current_database()) AS database_oid,
                   current_user AS connection_role,
                   inet_server_addr()::text AS server_address,
                   inet_server_port() AS server_port,
                   pg_postmaster_start_time() AS postmaster_start_time,
                   encode(textsend(current_setting('data_directory')), 'hex') AS data_directory_hex,
                   (pg_control_system()).system_identifier::text AS cluster_system_identifier,
                   version() AS server_version
            """
        )
        row = cursor.fetchone()
    if row is None or row["database_name"] != preliminary["database_name"]:
        raise ReconciliationError("Connected database does not match the authorized target.")
    if preliminary["connection_role"] and row["connection_role"] != preliminary["connection_role"]:
        raise ReconciliationError("Connected PostgreSQL role does not match the target DSN.")
    effective_server_address = _normalized_server_address(row["server_address"])
    if effective_server_address not in SAFE_TARGET_HOSTS:
        raise ReconciliationError("Effective PostgreSQL server address is not loopback.")
    if row["server_port"] is None or int(row["server_port"]) != int(preliminary["port"]):
        raise ReconciliationError("Connected PostgreSQL port does not match the target DSN.")
    effective_data_dir = _normalized_data_directory(
        _decode_postgres_path_hex(row["data_directory_hex"]),
        field="effective PostgreSQL data directory",
    )
    authorized_data_dir = _normalized_data_directory(
        authorization.data_dir, field="authorization.data_dir"
    )
    if effective_data_dir != authorized_data_dir:
        raise ReconciliationError(
            "Effective PostgreSQL data directory does not match the authorized disposable cluster."
        )
    effective_cluster_system_identifier = str(row["cluster_system_identifier"] or "")
    if not effective_cluster_system_identifier:
        raise ReconciliationError(
            "Effective PostgreSQL cluster identity could not be proven."
        )
    if effective_cluster_system_identifier != authorization.cluster_system_identifier:
        raise ReconciliationError(
            "Effective PostgreSQL cluster identity does not match the authorization."
        )
    identity_payload = {
        "host": preliminary["host"],
        "port": preliminary["port"],
        "database_name": str(row["database_name"]),
        "database_oid": str(row["database_oid"]),
        "connection_role": str(row["connection_role"]),
        "server_address": effective_server_address,
        "server_port": row["server_port"],
        "postmaster_start_time": _iso(row["postmaster_start_time"]),
        "data_directory": effective_data_dir,
        "cluster_system_identifier": effective_cluster_system_identifier,
        "server_version": str(row["server_version"]),
    }
    return {
        **preliminary,
        "database_oid": identity_payload["database_oid"],
        "connection_role": identity_payload["connection_role"],
        "server_address": identity_payload["server_address"],
        "server_port": identity_payload["server_port"],
        "postmaster_start_time": identity_payload["postmaster_start_time"],
        "data_directory": identity_payload["data_directory"],
        "cluster_system_identifier": identity_payload["cluster_system_identifier"],
        "server_version": identity_payload["server_version"],
        "instance_fingerprint": _sha256(identity_payload),
    }


def _bind_effective_schema(
    connection: psycopg.Connection[dict[str, Any]],
    *,
    schema: str,
    expected_schema: dict[str, Any],
) -> None:
    """Bind and verify the schema on the connection that will do the work."""
    schema = _safe_identifier(schema, field="schema")
    connection.execute(
        sql.SQL("SET LOCAL search_path TO {}, pg_catalog").format(sql.Identifier(schema))
    )
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT current_schema() AS current_schema,
                   current_setting('search_path') AS effective_search_path,
                   to_regclass(%s) AS accounts_relation
            """,
            (f"{schema}.sgi_user_accounts",),
        )
        row = cursor.fetchone()
    if row is None or row["current_schema"] != schema:
        raise ReconciliationError("Effective PostgreSQL schema does not match the approved schema.")
    if row["accounts_relation"] is None:
        raise ReconciliationError("Approved schema does not contain the managed SGI tables.")
    effective_fingerprint = fingerprint_digest(fingerprint_payload(connection, schema))
    if effective_fingerprint != expected_schema.get("fingerprint"):
        raise ReconciliationError(
            "Effective PostgreSQL schema fingerprint does not match the approved plan."
        )


def _validate_effective_operation_connection(
    connection: psycopg.Connection[dict[str, Any]],
    *,
    preliminary_target: dict[str, Any],
    plan_target: dict[str, Any],
    expected_schema: dict[str, Any],
    authorization: IsolatedTargetAuthorization,
) -> dict[str, Any]:
    """Revalidate identity and schema in the connection doing the operation."""
    actual = _inspect_target_connection(connection, preliminary_target, authorization)
    if _target_without_label(plan_target) != actual:
        raise ReconciliationError(
            "Effective PostgreSQL connection is not the identity bound to the plan."
        )
    schema_info = _assert_schema(
        "",
        plan_target["schema"],
        connection=connection,
    )
    if schema_info != expected_schema:
        raise ReconciliationError("Plan schema preflight no longer matches the target schema.")
    _bind_effective_schema(
        connection,
        schema=plan_target["schema"],
        expected_schema=expected_schema,
    )
    return actual


def _target_without_label(target: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in target.items()
        if key not in {"label", "authorization"}
    }


def _state_view(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Return only authorization-relevant state, excluding volatile timestamps."""
    return {
        "account": {
            "user_id": snapshot["account"]["user_id"],
            "profile": snapshot["account"]["profile"],
            "status": snapshot["account"]["status"],
            "active": snapshot["account"]["active"],
        },
        "privilege_version": snapshot.get("privilege_version"),
        "grants": [
            {"capability": row["capability"], "active": row["active"]}
            for row in snapshot["grants"]
        ],
        "delegations": [
            {
                "course_id": row["course_id"],
                "active": row["active"],
                "can_parameterize_rules": row["can_parameterize_rules"],
                "valid_from": row["valid_from"],
                "valid_to": row["valid_to"],
            }
            for row in snapshot["delegations"]
        ],
    }


def state_fingerprint(snapshot: dict[str, Any]) -> str:
    return _sha256(_state_view(snapshot))


def _copy_with_grant(snapshot: dict[str, Any], capability: str) -> dict[str, Any]:
    updated = deepcopy(snapshot)
    updated["grants"].append({"capability": capability, "active": True})
    if updated.get("privilege_version") is not None:
        updated["privilege_version"] += 1
    updated["grants"].sort(key=lambda row: (row["capability"], not row["active"]))
    return updated


def _event_has(events: list[dict[str, Any]], action_type: str, marker: str) -> bool:
    return any(
        event["action_type"] == action_type and marker in event["detail"]
        for event in events
    )


def _detail_fields(detail: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for item in detail.split(";"):
        if "=" not in item:
            continue
        key, value = item.split("=", 1)
        if key and key not in fields:
            fields[key] = value
    return fields


def _capability_events(
    events: list[dict[str, Any]], capability: str
) -> list[dict[str, Any]]:
    return [
        event
        for event in events
        if _detail_fields(event["detail"]).get("capability") == capability
    ]


def _historical_baseline_evidence(
    events: list[dict[str, Any]], *, user_id: str, profile: str, capability: str
) -> list[dict[str, Any]]:
    """Return only independently verifiable never-granted evidence.

    V30 has no per-grant history table.  Therefore an empty current row is not
    evidence.  The only automatic path accepts a structured, successful,
    per-capability historical baseline event and rejects any later grant or
    revoke event for that capability.
    """
    candidates: list[dict[str, Any]] = []
    for event in events:
        fields = _detail_fields(event["detail"])
        if (
            event["action_type"] == HISTORICAL_BASELINE_ACTION
            and event.get("result") == "SUCCESS"
            and fields.get("entity") == "user_privilege"
            and fields.get("kind") == "CAPABILITY"
            and fields.get("user_id") == user_id
            and fields.get("profile") == profile
            and fields.get("capability") == capability
            and fields.get("historical_state") == "NEVER_GRANTED"
            and fields.get("evidence_id")
            and fields.get("source")
        ):
            candidates.append(
                {
                    "action_type": event["action_type"],
                    "occurred_at": event["occurred_at"],
                    "detail": event["detail"],
                    "result": event["result"],
                }
            )
    if not candidates:
        return []
    latest = max(candidates, key=lambda event: event["occurred_at"] or "")
    latest_at = latest["occurred_at"] or ""
    conflicting = [
        event
        for event in _capability_events(events, capability)
        if event["action_type"] in {"CAPABILITY_GRANTED", "CAPABILITY_REVOKED"}
        and (event["occurred_at"] or "") >= latest_at
    ]
    return [] if conflicting else [latest]


def _classify_snapshot(snapshot: dict[str, Any], generated_at: datetime) -> dict[str, Any]:
    account = snapshot["account"]
    profile_value = account["profile"]
    try:
        profile = UserProfile(profile_value)
    except (TypeError, ValueError):
        profile = None
    active_grants = {
        row["capability"] for row in snapshot["grants"] if row["active"]
    }
    grant_rows = {row["capability"]: row for row in snapshot["grants"]}
    events = snapshot["history"]

    defaults = [cap.value for cap in DEFAULT_CAPABILITIES_BY_PROFILE.get(profile, ())]
    conditional = [
        cap.value for cap in CONDITIONAL_CAPABILITIES_BY_PROFILE.get(profile, ())
    ]
    reserved = sorted(cap.value for cap in RESERVED_CAPABILITIES)
    incompatible = sorted(
        capability
        for capability in active_grants
        if profile is None or not is_capability_compatible(profile, Capability(capability))
    )
    dependencies_missing = {
        capability: sorted(
            dependency.value
            for dependency in capability_dependencies(Capability(capability))
            if dependency.value not in active_grants
        )
        for capability in active_grants
        if capability in {item.value for item in Capability}
        and capability_dependencies(Capability(capability))
        and not capability_dependencies(Capability(capability)).issubset(
            {Capability(value) for value in active_grants if value in {item.value for item in Capability}}
        )
    }
    profile_established = bool(
        profile
        and (
            _event_has(
                events,
                "PRIVILEGED_ACCOUNT_PROVISIONED",
                f"profile={profile.value};",
            )
            or _event_has(events, "PROFILE_GRANTED", f"after={profile.value};")
        )
    )

    proposed_changes: list[dict[str, Any]] = []
    ambiguous: list[str] = []
    revoked: list[str] = []
    conditional_absent: list[str] = []
    reserved_items: list[str] = []
    default_missing: list[str] = []
    items_without_change: list[str] = []

    for capability in sorted(set(defaults + conditional + reserved)):
        grant = grant_rows.get(capability)
        if capability in reserved:
            reserved_items.append(capability)
            items_without_change.append(capability)
            continue
        if capability in active_grants:
            if capability in conditional:
                items_without_change.append(capability)
            continue
        if capability in conditional:
            conditional_absent.append(capability)
            items_without_change.append(capability)
            continue
        default_missing.append(capability)
        history_for_capability = _capability_events(events, capability)
        explicitly_revoked = any(
            event["action_type"] == "CAPABILITY_REVOKED"
            for event in history_for_capability
        )
        if explicitly_revoked:
            revoked.append(capability)
            items_without_change.append(capability)
            continue
        baseline_evidence = _historical_baseline_evidence(
            events,
            user_id=account["user_id"],
            profile=profile_value or "",
            capability=capability,
        )
        proven_never_granted = (
            grant is None
            and profile_established
            and bool(baseline_evidence)
            and account["active"]
            and account["status"] == "ATIVA"
        )
        if proven_never_granted:
            proposed_changes.append(
                {
                    "action": "GRANT_DEFAULT",
                    "capability": capability,
                    "reason": "DEFAULT_PROVEN_NEVER_GRANTED",
                    "evidence": [
                        "structured CAPABILITY_HISTORICAL_BASELINE records NEVER_GRANTED",
                        "baseline evidence has a source and evidence_id and result SUCCESS",
                        "no CAPABILITY_GRANTED or CAPABILITY_REVOKED event follows the baseline",
                        "no current grant row exists",
                    ],
                    "historical_evidence": baseline_evidence,
                }
            )
        else:
            ambiguous.append(capability)
            items_without_change.append(capability)

    expired_delegations = [
        row["course_id"]
        for row in snapshot["delegations"]
        if row["valid_to"] is not None
        and row["valid_to"] <= generated_at.isoformat()
    ]
    active_delegations = [
        row["course_id"]
        for row in snapshot["delegations"]
        if row["active"]
        and row["valid_from"] <= generated_at.isoformat()
        and (row["valid_to"] is None or row["valid_to"] > generated_at.isoformat())
    ]
    identity_inactive = account["status"] != "ATIVA" or not account["active"]
    if identity_inactive:
        proposed_changes = []
        ambiguous = []
        default_missing = []

    if identity_inactive:
        classification = "IDENTITY_INACTIVE_NO_ACTION"
    elif incompatible:
        classification = "INCOMPATIBLE_GRANT_HUMAN_TREATMENT"
    elif ambiguous:
        classification = "DEFAULT_ABSENT_HUMAN_DECISION"
    elif proposed_changes:
        classification = "DEFAULT_NEVER_GRANTED_PROPOSE_GRANT"
    else:
        classification = "NO_AUTOMATIC_CHANGE"

    decision_required = bool(incompatible or ambiguous)
    informational_proposed_changes = proposed_changes
    if decision_required:
        # Keep the diagnostic candidates visible, but never export them as
        # executable changes for an account that also needs human treatment.
        proposed_changes = []
        items_without_change.extend(
            item["capability"] for item in informational_proposed_changes
        )
    return {
        "user_id": account["user_id"],
        "profile": profile_value,
        "identity_status": account["status"],
        "identity_active": account["active"],
        "state_before_fingerprint": state_fingerprint(snapshot),
        "state_after_fingerprint": _state_after_fingerprint(snapshot, proposed_changes),
        "current_grants": snapshot["grants"],
        "default_capabilities_expected": defaults,
        "conditional_capabilities": conditional,
        "reserved_capabilities": reserved,
        "capabilities_absent": sorted(set(default_missing + conditional_absent)),
        "grants_incompatible_with_profile": incompatible,
        "conditional_grants_missing_dependencies": dependencies_missing,
        "expired_delegations": sorted(expired_delegations),
        "active_delegations": sorted(active_delegations),
        "historical_evidence": events,
        "classification": classification,
        "proposed_changes": proposed_changes,
        "informational_proposed_changes": informational_proposed_changes,
        "items_without_change": sorted(set(items_without_change + revoked + reserved_items)),
        "blocked_items": sorted(set(ambiguous + incompatible)),
        "human_decision_required": decision_required,
        "decision_reasons": {
            "ambiguous_defaults": ambiguous,
            "incompatible_grants": incompatible,
            "intentionally_revoked_defaults": revoked,
        },
    }


def _state_after_fingerprint(
    snapshot: dict[str, Any], changes: list[dict[str, Any]]
) -> str:
    updated = deepcopy(snapshot)
    for change in changes:
        updated = _copy_with_grant(updated, change["capability"])
    return state_fingerprint(updated)


def _load_snapshots(connection: psycopg.Connection[dict[str, Any]]) -> list[dict[str, Any]]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT account.user_id, account.profile, account.status, account.active,
                   account.created_at, account.updated_at, privilege_state.version
            FROM sgi_user_accounts AS account
            LEFT JOIN sgi_user_privilege_states AS privilege_state
              ON privilege_state.user_id = account.user_id
            ORDER BY account.user_id
            """
        )
        accounts = cursor.fetchall()
    snapshots: list[dict[str, Any]] = []
    for account in accounts:
        user_id = str(account["user_id"])
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT capability, active, granted_at, revoked_at, updated_at
                FROM sgi_user_capability_grants
                WHERE user_id = %s
                ORDER BY capability
                """,
                (user_id,),
            )
            grants = [
                {
                    "capability": str(row["capability"]),
                    "active": bool(row["active"]),
                    "granted_at": _iso(row["granted_at"]),
                    "revoked_at": _iso(row["revoked_at"]),
                    "updated_at": _iso(row["updated_at"]),
                }
                for row in cursor.fetchall()
            ]
            cursor.execute(
                """
                SELECT course_id, active, can_parameterize_rules, valid_from, valid_to
                FROM sgi_validator_courses
                WHERE user_id = %s
                ORDER BY course_id
                """,
                (user_id,),
            )
            delegations = [
                {
                    "course_id": str(row["course_id"]),
                    "active": bool(row["active"]),
                    "can_parameterize_rules": bool(row["can_parameterize_rules"]),
                    "valid_from": _iso(row["valid_from"]),
                    "valid_to": _iso(row["valid_to"]),
                }
                for row in cursor.fetchall()
            ]
            cursor.execute(
                """
                SELECT action_type, occurred_at, detail, result
                FROM sgi_audit_events
                WHERE entity_id = %s
                   OR detail LIKE %s
                ORDER BY occurred_at, event_id
                """,
                (user_id, f"%user_id={user_id};%"),
            )
            history = [
                {
                    "action_type": str(row["action_type"]),
                    "occurred_at": _iso(row["occurred_at"]),
                    "detail": str(row["detail"]),
                    "result": str(row["result"]) if row["result"] is not None else None,
                }
                for row in cursor.fetchall()
            ]
        snapshots.append(
            {
                "account": {
                    "user_id": user_id,
                    "profile": str(account["profile"]) if account["profile"] else None,
                    "status": str(account["status"]),
                    "active": bool(account["active"]),
                    "created_at": _iso(account["created_at"]),
                    "updated_at": _iso(account["updated_at"]),
                },
                "privilege_version": int(account["version"]) if account["version"] is not None else None,
                "grants": grants,
                "delegations": delegations,
                "history": history,
            }
        )
    return snapshots


def _assert_schema(
    connection_dsn: str,
    schema: str,
    *,
    connection: psycopg.Connection[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    schema = _safe_identifier(schema, field="schema")
    result = inspect_schema(connection_dsn, schema=schema, connection=connection)
    if result.state != "MANAGED" or result.current_version != EXPECTED_SCHEMA_VERSION:
        raise ReconciliationError(
            "Schema preflight did not report MANAGED at the expected Flyway version."
        )
    return {
        "state": result.state,
        "current_version": result.current_version,
        "application_table_count": result.application_table_count,
        "fingerprint_algorithm": result.fingerprint_algorithm,
        "fingerprint": result.fingerprint,
    }


def build_dry_run_plan(
    dsn: str,
    *,
    environment: str = "local-isolated",
    schema: str = "public",
    target_label: str = "local-isolated-synthetic",
    authorization: IsolatedTargetAuthorization | None = None,
) -> dict[str, Any]:
    preliminary_target = validate_isolated_target(
        dsn,
        environment=environment,
        schema=schema,
        authorization=authorization,
    )
    generated_at = datetime.now(UTC)
    with psycopg.connect(dsn, row_factory=dict_row) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        target = _inspect_target_connection(connection, preliminary_target, authorization)
        schema_info = _assert_schema(dsn, schema, connection=connection)
        _bind_effective_schema(
            connection,
            schema=schema,
            expected_schema=schema_info,
        )
        snapshots = _load_snapshots(connection)
    accounts = [_classify_snapshot(snapshot, generated_at) for snapshot in snapshots]
    changes = [
        {
            "user_id": account["user_id"],
            **change,
            "state_before_fingerprint": account["state_before_fingerprint"],
            "state_after_fingerprint": account["state_after_fingerprint"],
        }
        for account in accounts
        for change in account["proposed_changes"]
    ]
    decision_accounts = [
        account["user_id"] for account in accounts if account["human_decision_required"]
    ]
    blocked = [
        {
            "user_id": account["user_id"],
            "items": account["blocked_items"],
            "reason": account["classification"],
        }
        for account in accounts
        if account["blocked_items"]
    ]
    plan: dict[str, Any] = {
        "format": PLAN_FORMAT,
        "plan_id": f"p08-{uuid4().hex}",
        "policy": POLICY_ID,
        "generated_at": generated_at.isoformat(),
        "target": {
            **target,
            "label": _safe_identifier(target_label, field="target_label"),
            "authorization": authorization.as_dict(),
        },
        "schema": schema_info,
        "accounts": accounts,
        "changes": changes,
        "items_without_change": [
            {"user_id": account["user_id"], "items": account["items_without_change"]}
            for account in accounts
            if account["items_without_change"]
        ],
        "blocked_items": blocked,
        "human_decision_required": decision_accounts,
        "approval": {
            "approved": False,
            "approved_by": None,
            "approval_reference": None,
            "approved_at": None,
        },
        "summary": {
            "accounts_inventory": len(accounts),
            "accounts_with_proposed_changes": len({item["user_id"] for item in changes}),
            "proposed_grants": len(changes),
            "blocked_accounts": len(blocked),
            "human_decision_accounts": len(decision_accounts),
            "no_automatic_change_accounts": len(accounts) - len({item["user_id"] for item in changes}),
        },
    }
    plan["plan_sha256"] = plan_fingerprint(plan)
    return plan


def _fingerprint_payload(plan: dict[str, Any]) -> dict[str, Any]:
    payload = deepcopy(plan)
    payload.pop("plan_sha256", None)
    payload.pop("approval", None)
    return payload


def plan_fingerprint(plan: dict[str, Any]) -> str:
    return _sha256(_fingerprint_payload(plan))


def write_plan(plan: dict[str, Any], path: str | Path) -> None:
    target = Path(path)
    target.write_text(
        json.dumps(plan, ensure_ascii=False, indent=2, sort_keys=True, default=_json_default)
        + "\n",
        encoding="utf-8",
        newline="\n",
    )


def load_plan(path: str | Path) -> dict[str, Any]:
    try:
        plan = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReconciliationError("Plan could not be read as JSON.") from exc
    if not isinstance(plan, dict) or plan.get("format") != PLAN_FORMAT:
        raise ReconciliationError("Unsupported P08 plan format.")
    _validate_plan_structure(plan)
    return plan


def approve_plan(
    plan: dict[str, Any],
    *,
    approved_by: str,
    approval_reference: str,
) -> dict[str, Any]:
    _validate_plan_structure(plan)
    approved_by = _safe_identifier(approved_by, field="approved_by")
    approval_reference = _safe_identifier(
        approval_reference, field="approval_reference"
    )
    updated = deepcopy(plan)
    updated["approval"] = {
        "approved": True,
        "approved_by": approved_by,
        "approval_reference": approval_reference,
        "approved_at": datetime.now(UTC).isoformat(),
        "approved_plan_sha256": plan_fingerprint(plan),
    }
    if updated.get("plan_sha256") != updated["approval"]["approved_plan_sha256"]:
        raise ReconciliationError("Plan fingerprint changed unexpectedly during approval.")
    return updated


def _validate_plan_structure(plan: dict[str, Any]) -> None:
    if not isinstance(plan, dict) or plan.get("format") != PLAN_FORMAT:
        raise ReconciliationError("Unsupported P08 plan format.")
    if plan.get("plan_sha256") != plan_fingerprint(plan):
        raise ReconciliationError("Plan fingerprint does not match its contents.")
    if plan.get("policy") != POLICY_ID:
        raise ReconciliationError("Plan policy is not the active P08 policy.")
    try:
        generated_at = datetime.fromisoformat(str(plan["generated_at"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ReconciliationError("Plan generated_at is invalid.") from exc
    if generated_at.tzinfo is None:
        raise ReconciliationError("Plan generated_at must include a timezone.")
    target = plan.get("target")
    if not isinstance(target, dict):
        raise ReconciliationError("Plan target is required.")
    required_target_fields = {
        "environment", "host", "port", "connection_role", "host_class",
        "database_class", "database_name", "schema", "database_oid",
        "server_address", "server_port", "postmaster_start_time",
        "data_directory", "cluster_system_identifier", "server_version",
        "instance_fingerprint", "label", "authorization",
    }
    if not required_target_fields.issubset(target):
        raise ReconciliationError("Plan target is incomplete and cannot be trusted.")
    if target["environment"] != "local-isolated" or target["host"] not in SAFE_TARGET_HOSTS:
        raise ReconciliationError("Plan target is outside the isolated-target policy.")
    if int(target["port"]) in OPERATIONAL_POSTGRES_PORTS:
        raise ReconciliationError("Plan target uses an operational PostgreSQL port.")
    try:
        plan_authorization = IsolatedTargetAuthorization.from_dict(target["authorization"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ReconciliationError("Plan target authorization is invalid.") from exc
    if plan_authorization.port != int(target["port"]):
        raise ReconciliationError("Plan target port diverges from its authorization.")
    if {
        "host": plan_authorization.host,
        "database_name": plan_authorization.database_name,
        "connection_role": plan_authorization.user,
    } != {
        "host": target["host"],
        "database_name": target["database_name"],
        "connection_role": target["connection_role"],
    }:
        raise ReconciliationError("Plan target authorization does not identify the target.")
    _safe_identifier(target["database_name"], field="target.database_name")
    _safe_identifier(target["schema"], field="target.schema")
    _safe_identifier(target["label"], field="target.label")
    if not target["database_name"].startswith(SAFE_TARGET_PREFIXES):
        raise ReconciliationError("Plan target database is not synthetic.")
    if not isinstance(target["instance_fingerprint"], str) or len(target["instance_fingerprint"]) != 64:
        raise ReconciliationError("Plan target instance fingerprint is invalid.")
    schema = plan.get("schema")
    if not isinstance(schema, dict):
        raise ReconciliationError("Plan schema preflight is required.")
    if schema.get("state") != "MANAGED" or str(schema.get("current_version")) != EXPECTED_SCHEMA_VERSION:
        raise ReconciliationError("Plan schema is not the expected managed Flyway schema.")
    if not isinstance(plan.get("accounts"), list) or not isinstance(plan.get("changes"), list):
        raise ReconciliationError("Plan accounts and changes must be lists.")
    accounts_by_id: dict[str, dict[str, Any]] = {}
    for account in plan["accounts"]:
        if not isinstance(account, dict):
            raise ReconciliationError("Plan account entry is invalid.")
        user_id = account.get("user_id")
        _safe_identifier(user_id, field="account.user_id")
        if user_id in accounts_by_id:
            raise ReconciliationError("Plan contains a duplicate account.")
        accounts_by_id[user_id] = account
    changed_keys: set[tuple[str, str]] = set()
    for change in plan["changes"]:
        if not isinstance(change, dict):
            raise ReconciliationError("Plan change entry is invalid.")
        user_id = _safe_identifier(change.get("user_id"), field="change.user_id")
        capability_value = change.get("capability")
        try:
            capability = Capability(capability_value)
        except (TypeError, ValueError) as exc:
            raise ReconciliationError("Plan contains an unknown capability.") from exc
        key = (user_id, capability.value)
        if key in changed_keys:
            raise ReconciliationError("Plan contains duplicate changes.")
        changed_keys.add(key)
        account = accounts_by_id.get(user_id)
        if account is None:
            raise ReconciliationError("Plan change references an unknown account.")
        try:
            profile = UserProfile(account.get("profile"))
        except (TypeError, ValueError) as exc:
            raise ReconciliationError("Plan change references an invalid profile.") from exc
        grant_class = capability_grant_class(profile, capability)
        if grant_class is None or grant_class.value != "DEFAULT":
            raise ReconciliationError("Plan change is not a normative default for the account profile.")
        if change.get("action") != "GRANT_DEFAULT" or change.get("reason") != "DEFAULT_PROVEN_NEVER_GRANTED":
            raise ReconciliationError("Plan contains an unsupported mutation.")
        if not isinstance(change.get("historical_evidence"), list) or not change["historical_evidence"]:
            raise ReconciliationError("Plan change lacks structured historical evidence.")
        proposed = [
            item for item in account.get("proposed_changes", [])
            if isinstance(item, dict)
            and item.get("capability") == capability.value
            and item.get("action") == change.get("action")
        ]
        if len(proposed) != 1:
            raise ReconciliationError("Plan change is not present in the account classification.")
        if change.get("state_before_fingerprint") != account.get("state_before_fingerprint"):
            raise ReconciliationError("Plan change state-before fingerprint is inconsistent.")
        if change.get("state_after_fingerprint") != account.get("state_after_fingerprint"):
            raise ReconciliationError("Plan change state-after fingerprint is inconsistent.")
    human_decision_required = plan.get("human_decision_required", [])
    if not isinstance(human_decision_required, list) or any(
        not isinstance(item, str) or item not in accounts_by_id for item in human_decision_required
    ):
        raise ReconciliationError("Plan human-decision references are invalid.")
    if set(human_decision_required).intersection(user_id for user_id, _ in changed_keys):
        raise ReconciliationError("Plan selects an account that still requires human decision.")


def _require_approved_plan(plan: dict[str, Any]) -> None:
    _validate_plan_structure(plan)
    try:
        generated_at = datetime.fromisoformat(str(plan["generated_at"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ReconciliationError("Plan generated_at is invalid.") from exc
    approval = plan.get("approval")
    if not isinstance(approval, dict) or approval.get("approved") is not True:
        raise ReconciliationError("An explicit approved plan is required.")
    for field in ("approved_by", "approval_reference", "approved_at"):
        if not isinstance(approval.get(field), str):
            raise ReconciliationError(f"approval.{field} is required.")
        _safe_identifier(approval[field], field=f"approval.{field}")
    try:
        approved_at = datetime.fromisoformat(approval["approved_at"])
    except ValueError as exc:
        raise ReconciliationError("approval.approved_at is invalid.") from exc
    if approved_at.tzinfo is None or approved_at > datetime.now(UTC):
        raise ReconciliationError("approval.approved_at is not a valid past timestamp.")
    if approved_at < generated_at:
        raise ReconciliationError("approval.approved_at predates plan generation.")
    approved_plan_sha256 = approval.get("approved_plan_sha256")
    current_plan_sha256 = plan_fingerprint(plan)
    if approved_plan_sha256 != current_plan_sha256 or approved_plan_sha256 != plan.get("plan_sha256"):
        raise ReconciliationError(
            "Approval is not bound to the current plan content."
        )
    decision_users = set(plan.get("human_decision_required", []))
    changed_users = {change.get("user_id") for change in plan.get("changes", [])}
    if decision_users.intersection(changed_users):
        raise ReconciliationError(
            "Plan contains unresolved human-decision items for an account also selected for change."
        )


def _validate_operation_target(
    dsn: str,
    plan: dict[str, Any],
    *,
    environment: str,
    authorization: IsolatedTargetAuthorization | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    _validate_plan_structure(plan)
    plan_target = plan["target"]
    authorization = _validate_authorization_descriptor(authorization)
    if plan_target["authorization"] != authorization.as_dict():
        raise ReconciliationError(
            "Supplied disposable cluster authorization does not match the approved plan."
        )
    preliminary = validate_isolated_target(
        dsn,
        environment=environment,
        schema=plan_target["schema"],
        authorization=authorization,
    )
    if _target_without_label(plan_target).get("database_name") != preliminary["database_name"]:
        raise ReconciliationError("Plan target database does not match the supplied target.")
    return preliminary, plan["schema"]


def _runtime_snapshot(
    connection: psycopg.Connection[dict[str, Any]], user_id: str
) -> dict[str, Any]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT account.user_id, account.profile, account.status, account.active,
                   account.created_at, account.updated_at, privilege_state.version
            FROM sgi_user_accounts AS account
            LEFT JOIN sgi_user_privilege_states AS privilege_state
              ON privilege_state.user_id = account.user_id
            WHERE account.user_id = %s
            FOR UPDATE OF account
            """,
            (user_id,),
        )
        account = cursor.fetchone()
        if account is None:
            raise ReconciliationError(f"Account {user_id} no longer exists.")
        cursor.execute(
            """
            SELECT capability, active, granted_at, revoked_at, updated_at
            FROM sgi_user_capability_grants
            WHERE user_id = %s
            ORDER BY capability
            FOR UPDATE
            """,
            (user_id,),
        )
        grants = [
            {"capability": str(row["capability"]), "active": bool(row["active"])}
            for row in cursor.fetchall()
        ]
        cursor.execute(
            """
            SELECT course_id, active, can_parameterize_rules, valid_from, valid_to
            FROM sgi_validator_courses
            WHERE user_id = %s
            ORDER BY course_id
            FOR UPDATE
            """,
            (user_id,),
        )
        delegations = [
            {
                "course_id": str(row["course_id"]),
                "active": bool(row["active"]),
                "can_parameterize_rules": bool(row["can_parameterize_rules"]),
                "valid_from": _iso(row["valid_from"]),
                "valid_to": _iso(row["valid_to"]),
            }
            for row in cursor.fetchall()
        ]
        cursor.execute(
            """
            SELECT action_type, occurred_at, detail, result
            FROM sgi_audit_events
            WHERE entity_id = %s OR detail LIKE %s
            ORDER BY occurred_at, event_id
            """,
            (user_id, f"%user_id={user_id};%"),
        )
        history = [
            {
                "action_type": str(row["action_type"]),
                "occurred_at": _iso(row["occurred_at"]),
                "detail": str(row["detail"]),
                "result": str(row["result"]) if row["result"] is not None else None,
            }
            for row in cursor.fetchall()
        ]
    return {
        "account": {
            "user_id": str(account["user_id"]),
            "profile": str(account["profile"]) if account["profile"] else None,
            "status": str(account["status"]),
            "active": bool(account["active"]),
        },
        "privilege_version": int(account["version"]) if account["version"] is not None else None,
        "grants": grants,
        "delegations": delegations,
        "history": history,
    }


def _validate_runtime_change(
    runtime: dict[str, Any],
    changes: list[dict[str, Any]],
    *,
    plan_account: dict[str, Any],
    now: datetime,
) -> None:
    if not changes:
        return
    if (
        plan_account.get("user_id") != runtime["account"]["user_id"]
        or plan_account.get("human_decision_required") is not False
        or plan_account.get("blocked_items")
    ):
        raise ReconciliationError(
            f"Plan classification is not eligible for automatic mutation for user_id={runtime['account']['user_id']}."
        )
    change = changes[0]
    if state_fingerprint(runtime) != change.get("state_before_fingerprint"):
        raise ReconciliationError(
            f"Plan stale for user_id={runtime['account']['user_id']}; current state differs from plan."
        )
    classification = _classify_snapshot(runtime, now)
    if classification["human_decision_required"] or classification["blocked_items"]:
        raise ReconciliationError(
            "Current account classification requires human decision; automatic mutation is blocked."
        )
    expected_by_capability = {
        item.get("capability"): item for item in classification["proposed_changes"]
    }
    for change in changes:
        expected = expected_by_capability.get(change.get("capability"))
        if expected is None or expected.get("reason") != "DEFAULT_PROVEN_NEVER_GRANTED":
            raise ReconciliationError(
                f"Change is no longer normatively eligible for user_id={runtime['account']['user_id']}."
            )
        if change.get("historical_evidence") != expected.get("historical_evidence"):
            raise ReconciliationError(
                f"Historical evidence changed for user_id={runtime['account']['user_id']}."
            )
    expected_after = _state_after_fingerprint(runtime, changes)
    if any(change.get("state_after_fingerprint") != expected_after for change in changes):
        raise ReconciliationError(
            f"Plan state-after fingerprint is not valid for user_id={runtime['account']['user_id']}."
        )


def _audit_event(
    audit_service: AuditService,
    writer: PostgresAuditEventRepository,
    connection: psycopg.Connection[dict[str, Any]],
    *,
    action_type: str,
    user_id: str,
    capability: str,
    plan: dict[str, Any],
    operator_id: str,
    result: str,
) -> None:
    detail = (
        "entity=user_privilege;kind=CAPABILITY;"
        f"capability={capability};before=INACTIVE;after={('ACTIVE' if action_type == 'RECONCILIATION_APPLIED' else 'INACTIVE')};"
        f"plan_id={plan['plan_id']};plan_sha256={plan['plan_sha256'][:24]};"
        f"operator_id={operator_id};result={result}"
    )
    event = audit_service.prepare_event(
        RecordAuditEventCommand(
            actor=AuditActor.system(),
            action_type=action_type,
            detail=detail,
            entity_type="user_privilege",
            entity_id=user_id,
            result=result,
        )
    )
    writer.append_event_in_transaction(event, connection)


def apply_plan(
    dsn: str,
    plan: dict[str, Any],
    *,
    environment: str = "local-isolated",
    operator_id: str,
    authorization: IsolatedTargetAuthorization | None = None,
    failure_after: int | None = None,
) -> dict[str, Any]:
    _require_approved_plan(plan)
    target, _ = _validate_operation_target(
        dsn,
        plan,
        environment=environment,
        authorization=authorization,
    )
    preliminary_target = validate_isolated_target(
        dsn,
        environment=environment,
        schema=plan["target"]["schema"],
        authorization=authorization,
    )
    schema_info = plan["schema"]
    operator_id = _safe_identifier(operator_id, field="operator_id")
    writer = PostgresAuditEventRepository(dsn)
    audit_service = AuditService(writer)
    changes = sorted(plan.get("changes", []), key=lambda item: (item["user_id"], item["capability"]))
    changes_by_user: dict[str, list[dict[str, Any]]] = {}
    for change in changes:
        changes_by_user.setdefault(change["user_id"], []).append(change)
    applied = 0
    with psycopg.connect(dsn, row_factory=dict_row) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        target = _validate_effective_operation_connection(
            connection,
            preliminary_target=preliminary_target,
            plan_target=plan["target"],
            expected_schema=schema_info,
            authorization=authorization,
        )
        for user_id, user_changes in changes_by_user.items():
            user_id = _safe_identifier(user_id, field="change.user_id")
            runtime = _runtime_snapshot(connection, user_id)
            current_fingerprint = state_fingerprint(runtime)
            expected_before = user_changes[0]["state_before_fingerprint"]
            expected_after = user_changes[0]["state_after_fingerprint"]
            if current_fingerprint == expected_after:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT COUNT(*) AS count
                        FROM sgi_audit_events
                        WHERE entity_id = %s
                          AND action_type = 'RECONCILIATION_APPLIED'
                          AND detail LIKE %s
                        """,
                        (user_id, f"%plan_id={plan['plan_id']};%"),
                    )
                    already_applied = int(cursor.fetchone()["count"])
                if already_applied == len(user_changes):
                    continue
            if current_fingerprint != expected_before:
                raise ReconciliationError(
                    f"Plan stale for user_id={user_id}; current state differs from plan."
                )
            plan_account = next(
                (
                    account
                    for account in plan["accounts"]
                    if account.get("user_id") == user_id
                ),
                None,
            )
            if plan_account is None:
                raise ReconciliationError(f"Plan has no classification for user_id={user_id}.")
            _validate_runtime_change(
                runtime,
                user_changes,
                plan_account=plan_account,
                now=datetime.now(UTC),
            )
            for change in user_changes:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO sgi_user_capability_grants (
                            user_id, capability, active, granted_at, revoked_at, updated_at
                        ) VALUES (%s, %s, TRUE, clock_timestamp(), NULL, clock_timestamp())
                        ON CONFLICT (user_id, capability) DO NOTHING
                        """,
                        (user_id, change["capability"]),
                    )
                    if cursor.rowcount != 1:
                        raise ReconciliationError(
                            f"Grant changed concurrently for user_id={user_id}."
                        )
                _bump_privilege_version(connection, runtime, user_id)
                _audit_event(
                    audit_service,
                    writer,
                    connection,
                    action_type="RECONCILIATION_APPLIED",
                    user_id=user_id,
                    capability=change["capability"],
                    plan=plan,
                    operator_id=operator_id,
                    result="SUCCESS",
                )
                applied += 1
                if failure_after is not None and applied >= failure_after:
                    raise RuntimeError("Injected P08 application failure for atomicity test.")
        connection.commit()
    return {
        "status": "APPLIED" if applied else "IDEMPOTENT_NOOP",
        "plan_id": plan["plan_id"],
        "plan_sha256": plan["plan_sha256"],
        "target": target,
        "changed_items": applied,
    }


def rollback_plan(
    dsn: str,
    plan: dict[str, Any],
    *,
    environment: str = "local-isolated",
    operator_id: str,
    authorization: IsolatedTargetAuthorization | None = None,
) -> dict[str, Any]:
    _require_approved_plan(plan)
    target, _ = _validate_operation_target(
        dsn,
        plan,
        environment=environment,
        authorization=authorization,
    )
    preliminary_target = validate_isolated_target(
        dsn,
        environment=environment,
        schema=plan["target"]["schema"],
        authorization=authorization,
    )
    schema_info = plan["schema"]
    operator_id = _safe_identifier(operator_id, field="operator_id")
    writer = PostgresAuditEventRepository(dsn)
    audit_service = AuditService(writer)
    changes = sorted(plan.get("changes", []), key=lambda item: (item["user_id"], item["capability"]))
    changes_by_user: dict[str, list[dict[str, Any]]] = {}
    for change in changes:
        changes_by_user.setdefault(change["user_id"], []).append(change)
    rolled_back = 0
    with psycopg.connect(dsn, row_factory=dict_row) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        target = _validate_effective_operation_connection(
            connection,
            preliminary_target=preliminary_target,
            plan_target=plan["target"],
            expected_schema=schema_info,
            authorization=authorization,
        )
        for user_id, user_changes in changes_by_user.items():
            user_id = _safe_identifier(user_id, field="change.user_id")
            runtime = _runtime_snapshot(connection, user_id)
            if state_fingerprint(runtime) != user_changes[0]["state_after_fingerprint"]:
                raise ReconciliationError(
                    f"Rollback blocked for user_id={user_id}; current state is not the applied state."
                )
            for change in user_changes:
                with connection.cursor() as cursor:
                    cursor.execute(
                    """
                    SELECT occurred_at
                    FROM sgi_audit_events
                    WHERE entity_id = %s
                      AND action_type = 'RECONCILIATION_APPLIED'
                      AND detail LIKE %s
                      AND detail LIKE %s
                    ORDER BY occurred_at DESC
                    LIMIT 1
                    """,
                    (
                        user_id,
                        f"%plan_id={plan['plan_id']};%",
                        f"%capability={change['capability']};%",
                    ),
                )
                    applied_event = cursor.fetchone()
                    if applied_event is None:
                        raise ReconciliationError(
                            f"Rollback has no matching application audit for user_id={user_id}."
                        )
                    cursor.execute(
                    """
                    SELECT active, updated_at
                    FROM sgi_user_capability_grants
                    WHERE user_id = %s AND capability = %s
                    FOR UPDATE
                    """,
                    (user_id, change["capability"]),
                )
                    grant = cursor.fetchone()
                    if grant is None or not grant["active"]:
                        raise ReconciliationError(
                            f"Rollback state is no longer active for user_id={user_id}."
                        )
                    if grant["updated_at"] > applied_event["occurred_at"]:
                        raise ReconciliationError(
                            f"Rollback blocked by a later grant change for user_id={user_id}."
                        )
                    cursor.execute(
                    """
                    UPDATE sgi_user_capability_grants
                    SET active = FALSE, revoked_at = clock_timestamp(), updated_at = clock_timestamp()
                    WHERE user_id = %s AND capability = %s AND active
                    """,
                        (user_id, change["capability"]),
                    )
                _bump_privilege_version(connection, runtime, user_id)
                _audit_event(
                    audit_service,
                    writer,
                    connection,
                    action_type="RECONCILIATION_ROLLED_BACK",
                    user_id=user_id,
                    capability=change["capability"],
                    plan=plan,
                    operator_id=operator_id,
                    result="SUCCESS",
                )
                rolled_back += 1
        connection.commit()
    return {
        "status": "ROLLED_BACK" if rolled_back else "NOOP",
        "plan_id": plan["plan_id"],
        "plan_sha256": plan["plan_sha256"],
        "target": target,
        "changed_items": rolled_back,
    }


def verify_plan_result(
    dsn: str,
    plan: dict[str, Any],
    *,
    environment: str = "local-isolated",
    authorization: IsolatedTargetAuthorization | None = None,
) -> dict[str, Any]:
    """Read-only postcondition check for the guide and tests."""
    _require_approved_plan(plan)
    target, _ = _validate_operation_target(
        dsn,
        plan,
        environment=environment,
        authorization=authorization,
    )
    preliminary_target = validate_isolated_target(
        dsn,
        environment=environment,
        schema=plan["target"]["schema"],
        authorization=authorization,
    )
    schema_info = plan["schema"]
    with psycopg.connect(dsn, row_factory=dict_row) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        target = _validate_effective_operation_connection(
            connection,
            preliminary_target=preliminary_target,
            plan_target=plan["target"],
            expected_schema=schema_info,
            authorization=authorization,
        )
        results = []
        for change in plan.get("changes", []):
            snapshot = _runtime_snapshot_read_only(connection, change["user_id"])
            results.append(
                {
                    "user_id": change["user_id"],
                    "capability": change["capability"],
                    "state_fingerprint": state_fingerprint(snapshot),
                    "matches_after": state_fingerprint(snapshot) == change["state_after_fingerprint"],
                }
            )
    return {"target": target, "plan_id": plan["plan_id"], "items": results}


def _runtime_snapshot_read_only(
    connection: psycopg.Connection[dict[str, Any]], user_id: str
) -> dict[str, Any]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT account.user_id, account.profile, account.status, account.active,
                   privilege_state.version
            FROM sgi_user_accounts AS account
            LEFT JOIN sgi_user_privilege_states AS privilege_state
              ON privilege_state.user_id = account.user_id
            WHERE account.user_id = %s
            """,
            (user_id,),
        )
        account = cursor.fetchone()
        if account is None:
            raise ReconciliationError(f"Account {user_id} no longer exists.")
        cursor.execute(
            "SELECT capability, active FROM sgi_user_capability_grants WHERE user_id = %s ORDER BY capability",
            (user_id,),
        )
        grants = [{"capability": str(row["capability"]), "active": bool(row["active"])} for row in cursor.fetchall()]
        cursor.execute(
            """
            SELECT course_id, active, can_parameterize_rules, valid_from, valid_to
            FROM sgi_validator_courses WHERE user_id = %s ORDER BY course_id
            """,
            (user_id,),
        )
        delegations = [
            {
                "course_id": str(row["course_id"]),
                "active": bool(row["active"]),
                "can_parameterize_rules": bool(row["can_parameterize_rules"]),
                "valid_from": _iso(row["valid_from"]),
                "valid_to": _iso(row["valid_to"]),
            }
            for row in cursor.fetchall()
        ]
        cursor.execute(
            """
            SELECT action_type, occurred_at, detail, result
            FROM sgi_audit_events
            WHERE entity_id = %s OR detail LIKE %s
            ORDER BY occurred_at, event_id
            """,
            (user_id, f"%user_id={user_id};%"),
        )
        history = [
            {
                "action_type": str(row["action_type"]),
                "occurred_at": _iso(row["occurred_at"]),
                "detail": str(row["detail"]),
                "result": str(row["result"]) if row["result"] is not None else None,
            }
            for row in cursor.fetchall()
        ]
    return {
        "account": {"user_id": str(account["user_id"]), "profile": str(account["profile"]) if account["profile"] else None, "status": str(account["status"]), "active": bool(account["active"])},
        "privilege_version": int(account["version"]) if account["version"] is not None else None,
        "grants": grants,
        "delegations": delegations,
        "history": history,
    }


def _bump_privilege_version(
    connection: psycopg.Connection[dict[str, Any]],
    runtime: dict[str, Any],
    user_id: str,
) -> None:
    if runtime.get("privilege_version") is None:
        return
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE sgi_user_privilege_states SET version = version + 1, updated_at = clock_timestamp() WHERE user_id = %s",
            (user_id,),
        )
        if cursor.rowcount != 1:
            raise ReconciliationError(
                f"Privilege version state disappeared for user_id={user_id}."
            )
