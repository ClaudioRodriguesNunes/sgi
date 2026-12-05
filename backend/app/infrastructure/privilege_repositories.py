from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from backend.app.domain.accounts import AccountStatus, UserProfile
from backend.app.domain.authorization import (
    Capability,
    capability_dependencies,
    default_capabilities_for_profile,
    is_capability_compatible,
)
from backend.app.infrastructure.audit_repositories import TransactionalAuditEventWriter
from backend.app.services.privilege_administration import (
    AdministrativeCourseDelegation,
    AdministrativePrivilegeState,
    PrivilegeAuditEventFactory,
    PrivilegeCommand,
    PrivilegeKind,
    PrivilegeOperation,
    PrivilegePermissionError,
    PrivilegeTargetInapplicableError,
    PrivilegeTargetNotFoundError,
    PrivilegeVersionConflictError,
)


class PostgresPrivilegeAdministrationRepository:
    def __init__(
        self,
        dsn: str,
        *,
        audit_event_writer: TransactionalAuditEventWriter,
    ) -> None:
        self._dsn = dsn
        self._audit_event_writer = audit_event_writer

    def list_active_capabilities(self, user_id: str) -> frozenset[Capability]:
        query = """
        SELECT capability
        FROM sgi_user_capability_grants
        WHERE user_id = %(user_id)s AND active
        ORDER BY capability
        """
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, {"user_id": user_id})
                rows = cursor.fetchall()
        return frozenset(Capability(str(row["capability"])) for row in rows)

    def get_state(self, user_id: str) -> AdministrativePrivilegeState | None:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            row = self._select_state(connection, user_id)
        return self._from_state_row(row) if row is not None else None

    def apply_command(
        self,
        *,
        actor_user_id: str,
        target_user_id: str,
        expected_version: int,
        command: PrivilegeCommand,
        audit_event_factory: PrivilegeAuditEventFactory,
    ) -> AdministrativePrivilegeState:
        with psycopg.connect(self._dsn, row_factory=dict_row) as connection:
            if not self._actor_can_manage(connection, actor_user_id):
                event = audit_event_factory(
                    action_type="PRIVILEGE_CHANGE_DENIED",
                    detail=(
                        "entity=user_privilege;result=DENIED;"
                        "reason=ACTOR_GRANT_NOT_ACTIVE"
                    ),
                    result="DENIED",
                )
                self._audit_event_writer.append_event_in_transaction(event, connection)
                connection.commit()
                raise PrivilegePermissionError(
                    "A capacidade administrativa não está ativa."
                )

            row = self._select_state(connection, target_user_id, for_update=True)
            if row is None:
                event = audit_event_factory(
                    action_type="PRIVILEGE_CHANGE_DENIED",
                    detail=(
                        "entity=user_privilege;result=DENIED;"
                        "reason=TARGET_NOT_FOUND"
                    ),
                    result="DENIED",
                )
                self._audit_event_writer.append_event_in_transaction(event, connection)
                connection.commit()
                raise PrivilegeTargetNotFoundError("Usuário-alvo não encontrado.")

            if row["version"] is None:
                self._record_and_raise_inapplicable(
                    connection,
                    audit_event_factory,
                    "TARGET_PROFILE_NOT_PRIVILEGED",
                    "Conta alvo precisa ter perfil VALIDADOR ou ADMINISTRADOR.",
                )

            state = self._from_state_row(row)
            if (
                state.profile not in {UserProfile.VALIDADOR, UserProfile.ADMINISTRADOR}
                or state.status is not AccountStatus.ATIVA
                or not state.active
            ):
                self._record_and_raise_inapplicable(
                    connection,
                    audit_event_factory,
                    "TARGET_NOT_ELIGIBLE",
                    "O usuário-alvo não está elegível para gestão de privilégios.",
                )

            if state.version != expected_version:
                event = audit_event_factory(
                    action_type="PRIVILEGE_CHANGE_CONFLICT",
                    detail=(
                        "entity=user_privilege;result=CONFLICT;"
                        f"expected_version={expected_version};current_version={state.version}"
                    ),
                    result="CONFLICT",
                )
                self._audit_event_writer.append_event_in_transaction(event, connection)
                connection.commit()
                raise PrivilegeVersionConflictError(
                    "O estado administrativo foi alterado; recarregue antes de tentar novamente."
                )

            self._validate_capability_command(
                connection,
                state=state,
                command=command,
                audit_event_factory=audit_event_factory,
            )

            changed, action_type, detail, course_id = self._apply(
                connection,
                state=state,
                command=command,
                audit_event_factory=audit_event_factory,
            )
            if not changed:
                connection.commit()
                current = self._select_state(connection, target_user_id)
                if current is None:
                    raise RuntimeError("Administrative state disappeared unexpectedly.")
                return self._from_state_row(current)

            now = datetime.now(UTC)
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE sgi_user_privilege_states
                    SET version = version + 1, updated_at = %(updated_at)s
                    WHERE user_id = %(user_id)s AND version = %(expected_version)s
                    """,
                    {
                        "user_id": target_user_id,
                        "expected_version": expected_version,
                        "updated_at": now,
                    },
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("Failed to advance the administrative version.")

            event = audit_event_factory(
                action_type=action_type,
                detail=detail,
                result="SUCCESS",
                course_id=course_id,
            )
            self._audit_event_writer.append_event_in_transaction(event, connection)
            connection.commit()
            current = self._select_state(connection, target_user_id)

        if current is None:
            raise RuntimeError("Administrative state disappeared unexpectedly.")
        return self._from_state_row(current)

    def _apply(
        self,
        connection: psycopg.Connection[dict[str, object]],
        *,
        state: AdministrativePrivilegeState,
        command: PrivilegeCommand,
        audit_event_factory: PrivilegeAuditEventFactory,
    ) -> tuple[bool, str, str, str | None]:
        if command.kind is PrivilegeKind.CAPABILITY:
            return self._apply_capability(connection, state, command)
        if command.kind is PrivilegeKind.COURSE:
            return self._apply_course(
                connection, state, command, audit_event_factory
            )
        if command.kind is PrivilegeKind.PROFILE:
            return self._apply_profile(
                connection, state, command, audit_event_factory
            )
        self._record_and_raise_inapplicable(
            connection,
            audit_event_factory,
            "UNKNOWN_PRIVILEGE_KIND",
            "Tipo de privilégio inválido.",
        )

    def _apply_capability(
        self,
        connection: psycopg.Connection[dict[str, object]],
        state: AdministrativePrivilegeState,
        command: PrivilegeCommand,
    ) -> tuple[bool, str, str, None]:
        capability = Capability(command.value)
        active_before = capability in state.capabilities
        active_after = command.operation is PrivilegeOperation.GRANT
        if active_before == active_after:
            return False, "CAPABILITY_UNCHANGED", "", None

        now = datetime.now(UTC)
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO sgi_user_capability_grants (
                    user_id, capability, active, granted_at, revoked_at, updated_at
                ) VALUES (
                    %(user_id)s, %(capability)s, %(active)s, %(granted_at)s,
                    %(revoked_at)s, %(updated_at)s
                )
                ON CONFLICT (user_id, capability) DO UPDATE SET
                    active = EXCLUDED.active,
                    granted_at = CASE
                        WHEN EXCLUDED.active THEN EXCLUDED.granted_at
                        ELSE sgi_user_capability_grants.granted_at
                    END,
                    revoked_at = EXCLUDED.revoked_at,
                    updated_at = EXCLUDED.updated_at
                """,
                {
                    "user_id": state.user_id,
                    "capability": capability.value,
                    "active": active_after,
                    "granted_at": now,
                    "revoked_at": None if active_after else now,
                    "updated_at": now,
                },
            )
        action = "CAPABILITY_GRANTED" if active_after else "CAPABILITY_REVOKED"
        detail = (
            "entity=user_privilege;kind=CAPABILITY;"
            f"capability={capability.value};before={'ACTIVE' if active_before else 'INACTIVE'};"
            f"after={'ACTIVE' if active_after else 'INACTIVE'};result=SUCCESS"
        )
        return True, action, detail, None

    def _validate_capability_command(
        self,
        connection: psycopg.Connection[dict[str, object]],
        *,
        state: AdministrativePrivilegeState,
        command: PrivilegeCommand,
        audit_event_factory: PrivilegeAuditEventFactory,
    ) -> None:
        if command.kind is not PrivilegeKind.CAPABILITY:
            return
        if command.operation is PrivilegeOperation.REVOKE:
            return
        capability = Capability(command.value)
        if not is_capability_compatible(state.profile, capability):
            self._record_and_raise_inapplicable(
                connection,
                audit_event_factory,
                "INCOMPATIBLE_CAPABILITY",
                (
                    f"A capacidade {capability.value} não é compatível com o perfil "
                    f"{state.profile.value}."
                ),
            )
        missing = capability_dependencies(capability).difference(state.capabilities)
        if missing:
            missing_text = ", ".join(sorted(item.value for item in missing))
            self._record_and_raise_inapplicable(
                connection,
                audit_event_factory,
                "MISSING_CAPABILITY_DEPENDENCY",
                (
                    f"A capacidade {capability.value} exige grant persistido ativo de: "
                    f"{missing_text}."
                ),
            )

    def _apply_course(
        self,
        connection: psycopg.Connection[dict[str, object]],
        state: AdministrativePrivilegeState,
        command: PrivilegeCommand,
        audit_event_factory: PrivilegeAuditEventFactory,
    ) -> tuple[bool, str, str, str]:
        if state.profile is not UserProfile.VALIDADOR:
            self._record_and_raise_inapplicable(
                connection,
                audit_event_factory,
                "TARGET_PROFILE_NOT_VALIDATOR",
                "Delegações de curso exigem alvo com perfil VALIDADOR.",
                course_id=command.value,
            )

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT active FROM sgi_courses WHERE course_id = %(course_id)s",
                {"course_id": command.value},
            )
            course = cursor.fetchone()
            if course is None:
                event = audit_event_factory(
                    action_type="PRIVILEGE_CHANGE_DENIED",
                    detail=(
                        "entity=user_privilege;result=DENIED;"
                        "reason=COURSE_NOT_FOUND"
                    ),
                    result="DENIED",
                    course_id=command.value,
                )
                self._audit_event_writer.append_event_in_transaction(event, connection)
                connection.commit()
                raise PrivilegeTargetNotFoundError("Curso não encontrado.")
            if command.operation is PrivilegeOperation.GRANT and not bool(course["active"]):
                self._record_and_raise_inapplicable(
                    connection,
                    audit_event_factory,
                    "COURSE_INACTIVE",
                    "Curso precisa estar ativo para nova delegação.",
                    course_id=command.value,
                )

            cursor.execute(
                """
                SELECT assignment_id, active, can_parameterize_rules, valid_from, valid_to
                FROM sgi_validator_courses
                WHERE user_id = %(user_id)s AND course_id = %(course_id)s
                FOR UPDATE
                """,
                {"user_id": state.user_id, "course_id": command.value},
            )
            assignment = cursor.fetchone()
            active_before = bool(assignment and assignment["active"])
            parameterize_before = bool(
                assignment and assignment["can_parameterize_rules"]
            )
            active_after = command.operation is PrivilegeOperation.GRANT
            now = datetime.now(UTC)
            valid_from_after = (
                command.valid_from.astimezone(UTC)
                if active_after and command.valid_from is not None
                else (assignment["valid_from"] if assignment is not None else now)
            )
            valid_to_after = (
                command.valid_to.astimezone(UTC)
                if active_after and command.valid_to is not None
                else (assignment["valid_to"] if assignment is not None else None)
            )
            parameterize_after = (
                bool(command.can_parameterize_rules)
                if active_after and command.can_parameterize_rules is not None
                else parameterize_before
            )
            if active_before == active_after and (
                not active_after
                or (
                    parameterize_before == parameterize_after
                    and assignment is not None
                    and assignment["valid_from"] == valid_from_after
                    and assignment["valid_to"] == valid_to_after
                )
            ):
                return False, "COURSE_SCOPE_UNCHANGED", "", command.value

            if active_after:
                values = {
                    "assignment_id": str(uuid4()),
                    "user_id": state.user_id,
                    "course_id": command.value,
                    "can_parameterize_rules": parameterize_after,
                    "now": now,
                    "valid_from": valid_from_after,
                    "valid_to": valid_to_after,
                }
                if assignment is None:
                    cursor.execute(
                        """
                        INSERT INTO sgi_validator_courses (
                            assignment_id, user_id, course_id, can_parameterize_rules,
                            active, created_at, updated_at, valid_from, valid_to
                        ) VALUES (
                            %(assignment_id)s, %(user_id)s, %(course_id)s,
                            %(can_parameterize_rules)s, TRUE, %(now)s, %(now)s,
                            %(valid_from)s, %(valid_to)s
                        )
                        """,
                        values,
                    )
                else:
                    # Existing delegations use a direct update so the requested
                    # flag is never lost in a create/upsert-only path.
                    cursor.execute(
                        """
                        UPDATE sgi_validator_courses
                        SET can_parameterize_rules = %(can_parameterize_rules)s,
                            active = TRUE,
                            updated_at = %(now)s,
                            valid_from = %(valid_from)s,
                            valid_to = %(valid_to)s
                        WHERE user_id = %(user_id)s AND course_id = %(course_id)s
                        """,
                        values,
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError(
                            "Failed to update the existing validator-course delegation."
                        )
            else:
                cursor.execute(
                    """
                    UPDATE sgi_validator_courses
                    SET active = FALSE, updated_at = %(now)s
                    WHERE user_id = %(user_id)s AND course_id = %(course_id)s
                      AND active
                    """,
                    {
                        "user_id": state.user_id,
                        "course_id": command.value,
                        "now": now,
                    },
                )

        if active_before and active_after and parameterize_before != parameterize_after:
            operation = (
                "DELEGATION_GRANTED" if parameterize_after else "DELEGATION_REVOKED"
            )
        elif active_after and assignment is None:
            operation = (
                "ASSIGNED_WITH_DELEGATION" if parameterize_after else "ASSIGNED"
            )
        elif active_after:
            operation = (
                "ACTIVATED_WITH_DELEGATION" if parameterize_after else "ACTIVATED"
            )
        else:
            operation = "DEACTIVATED"
        detail = (
            "entity=validator_course;kind=COURSE;"
            f"validator_user_id={state.user_id};course_id={command.value};"
            f"before={'ACTIVE' if active_before else 'INACTIVE'};"
            f"after={'ACTIVE' if active_after else 'INACTIVE'};"
            f"result=SUCCESS;operation={operation}"
        )
        return True, "VALIDATOR_COURSE_ASSIGNMENT_UPDATED", detail, command.value

    def _apply_profile(
        self,
        connection: psycopg.Connection[dict[str, object]],
        state: AdministrativePrivilegeState,
        command: PrivilegeCommand,
        audit_event_factory: PrivilegeAuditEventFactory,
    ) -> tuple[bool, str, str, None]:
        requested = UserProfile(command.value)
        if command.operation is PrivilegeOperation.REVOKE:
            if state.profile is not requested:
                self._record_and_raise_inapplicable(
                    connection,
                    audit_event_factory,
                    "PROFILE_NOT_CURRENT",
                    "O perfil informado não é o perfil primário atual.",
                )
            assert command.replacement_profile is not None
            target_profile = command.replacement_profile
            action_type = "PROFILE_REVOKED"
        else:
            target_profile = requested
            action_type = "PROFILE_GRANTED"

        if state.profile is target_profile:
            return False, "PROFILE_UNCHANGED", "", None

        now = datetime.now(UTC)
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE sgi_user_accounts
                SET profile = %(profile)s, updated_at = %(updated_at)s
                WHERE user_id = %(user_id)s
                """,
                {
                    "profile": target_profile.value,
                    "updated_at": now,
                    "user_id": state.user_id,
                },
            )
            cursor.execute(
                """
                UPDATE sgi_user_capability_grants
                SET active = FALSE, revoked_at = %(updated_at)s, updated_at = %(updated_at)s
                WHERE user_id = %(user_id)s AND active
                """,
                {"updated_at": now, "user_id": state.user_id},
            )
            revoked_capabilities = cursor.rowcount
            cursor.execute(
                """
                UPDATE sgi_validator_courses
                SET active = FALSE, updated_at = %(updated_at)s
                WHERE user_id = %(user_id)s AND active
                """,
                {"updated_at": now, "user_id": state.user_id},
            )
            revoked_courses = cursor.rowcount
            default_capabilities = default_capabilities_for_profile(target_profile)
            for capability in default_capabilities:
                cursor.execute(
                    """
                    INSERT INTO sgi_user_capability_grants (
                        user_id, capability, active, granted_at,
                        revoked_at, updated_at
                    ) VALUES (
                        %(user_id)s, %(capability)s, TRUE, %(updated_at)s,
                        NULL, %(updated_at)s
                    )
                    ON CONFLICT (user_id, capability) DO UPDATE SET
                        active = TRUE,
                        granted_at = EXCLUDED.granted_at,
                        revoked_at = NULL,
                        updated_at = EXCLUDED.updated_at
                    """,
                    {
                        "user_id": state.user_id,
                        "capability": capability.value,
                        "updated_at": now,
                    },
                )

        detail = (
            "entity=user_privilege;kind=PROFILE;"
            f"before={state.profile.value};after={target_profile.value};"
            f"capabilities_revoked={revoked_capabilities};"
            f"courses_revoked={revoked_courses};"
            f"default_capabilities={','.join(capability.value for capability in default_capabilities) or 'NONE'};"
            "result=SUCCESS"
        )
        return True, action_type, detail, None

    def _actor_can_manage(
        self,
        connection: psycopg.Connection[dict[str, object]],
        user_id: str,
    ) -> bool:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM sgi_user_accounts AS account
                    INNER JOIN sgi_user_capability_grants AS grant_row
                      ON grant_row.user_id = account.user_id
                    WHERE account.user_id = %(user_id)s
                      AND account.profile = 'ADMINISTRADOR'
                      AND account.status = 'ATIVA'
                      AND account.active
                      AND grant_row.capability = 'MANAGE_USERS_AND_DELEGATIONS'
                      AND grant_row.active
                ) AS allowed
                """,
                {"user_id": user_id},
            )
            row = cursor.fetchone()
        return bool(row and row["allowed"])

    def _select_state(
        self,
        connection: psycopg.Connection[dict[str, object]],
        user_id: str,
        *,
        for_update: bool = False,
    ) -> dict[str, object] | None:
        if for_update:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT user_id
                    FROM sgi_user_accounts
                    WHERE user_id = %(user_id)s
                    FOR UPDATE
                    """,
                    {"user_id": user_id},
                )
                if cursor.fetchone() is None:
                    return None
                cursor.execute(
                    """
                    SELECT version
                    FROM sgi_user_privilege_states
                    WHERE user_id = %(user_id)s
                    FOR UPDATE
                    """,
                    {"user_id": user_id},
                )
                cursor.fetchone()

        query = """
        SELECT
            account.user_id,
            account.name,
            account.profile,
            account.status,
            account.active,
            privilege_state.version,
            COALESCE((
                SELECT array_agg(grant_row.capability ORDER BY grant_row.capability)
                FROM sgi_user_capability_grants AS grant_row
                WHERE grant_row.user_id = account.user_id AND grant_row.active
            ), ARRAY[]::TEXT[]) AS capabilities,
            COALESCE((
                SELECT array_agg(scope.course_id ORDER BY scope.course_id)
                FROM sgi_validator_courses AS scope
                WHERE scope.user_id = account.user_id
                  AND scope.active
                  AND scope.valid_from <= NOW()
                  AND (scope.valid_to IS NULL OR scope.valid_to > NOW())
            ), ARRAY[]::TEXT[]) AS course_ids
            ,COALESCE((
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'course_id', scope.course_id,
                        'active', (
                            scope.active
                            AND scope.valid_from <= NOW()
                            AND (scope.valid_to IS NULL OR scope.valid_to > NOW())
                        ),
                        'can_parameterize_rules', scope.can_parameterize_rules
                    )
                    ORDER BY scope.course_id
                )
                FROM sgi_validator_courses AS scope
                WHERE scope.user_id = account.user_id
            ), '[]'::jsonb) AS course_delegations
        FROM sgi_user_accounts AS account
        LEFT JOIN sgi_user_privilege_states AS privilege_state
          ON privilege_state.user_id = account.user_id
        WHERE account.user_id = %(user_id)s
        """
        with connection.cursor() as cursor:
            cursor.execute(query, {"user_id": user_id})
            return cursor.fetchone()

    def _from_state_row(
        self,
        row: dict[str, object],
    ) -> AdministrativePrivilegeState:
        if row["profile"] is None or row["version"] is None:
            raise PrivilegeTargetInapplicableError(
                "O usuário-alvo não possui estado administrativo versionado."
            )
        return AdministrativePrivilegeState(
            user_id=str(row["user_id"]),
            name=str(row["name"]),
            profile=UserProfile(str(row["profile"])),
            status=AccountStatus(str(row["status"])),
            active=bool(row["active"]),
            capabilities=tuple(Capability(str(value)) for value in row["capabilities"]),
            course_ids=tuple(str(value) for value in row["course_ids"]),
            course_delegations=tuple(
                AdministrativeCourseDelegation(
                    course_id=str(value["course_id"]),
                    active=bool(value["active"]),
                    can_parameterize_rules=bool(value["can_parameterize_rules"]),
                )
                for value in row["course_delegations"]
            ),
            version=int(row["version"]),
        )

    def _record_and_raise_inapplicable(
        self,
        connection: psycopg.Connection[dict[str, object]],
        audit_event_factory: PrivilegeAuditEventFactory,
        reason: str,
        message: str,
        *,
        course_id: str | None = None,
    ) -> None:
        event = audit_event_factory(
            action_type="PRIVILEGE_CHANGE_DENIED",
            detail=(
                "entity=user_privilege;result=DENIED;"
                f"reason={reason}"
            ),
            result="DENIED",
            course_id=course_id,
        )
        self._audit_event_writer.append_event_in_transaction(event, connection)
        connection.commit()
        raise PrivilegeTargetInapplicableError(message)
