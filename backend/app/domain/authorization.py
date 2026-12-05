from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Mapping

from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile


class Capability(StrEnum):
    SUBMIT_OWN_CERTIFICATES = "SUBMIT_OWN_CERTIFICATES"
    VALIDATE_CERTIFICATES = "VALIDATE_CERTIFICATES"
    MANAGE_INSTITUTIONAL_FOLLOWUP = "MANAGE_INSTITUTIONAL_FOLLOWUP"
    PARAMETERIZE_COURSE_RULES = "PARAMETERIZE_COURSE_RULES"
    PUBLISH_COURSE_RULES = "PUBLISH_COURSE_RULES"
    MANAGE_COURSES_AND_GRADES = "MANAGE_COURSES_AND_GRADES"
    VIEW_OPERATIONAL_REPORTS = "VIEW_OPERATIONAL_REPORTS"
    EXPORT_DATA = "EXPORT_DATA"
    VIEW_DASHBOARDS = "VIEW_DASHBOARDS"
    MANAGE_USERS_AND_DELEGATIONS = "MANAGE_USERS_AND_DELEGATIONS"
    VIEW_AUDIT = "VIEW_AUDIT"
    REPROCESS_TASKS = "REPROCESS_TASKS"
    MANAGE_RETENTION = "MANAGE_RETENTION"
    AUTHORIZE_RETROACTIVE_RECALCULATION = "AUTHORIZE_RETROACTIVE_RECALCULATION"


class CapabilityGrantClass(StrEnum):
    """Classificação normativa de uma capability para um perfil."""

    DEFAULT = "DEFAULT"
    CONDITIONAL = "CONDITIONAL"
    PROHIBITED = "PROHIBITED"
    RESERVED = "RESERVED"


# These collections describe account constitution only.  They never act as a
# runtime authorization fallback: every operation must still read the active
# grants persisted for the actor.
_DEFAULT_CAPABILITIES_BY_PROFILE: dict[UserProfile, tuple[Capability, ...]] = {
    UserProfile.ALUNO: (
        Capability.SUBMIT_OWN_CERTIFICATES,
        Capability.VIEW_OPERATIONAL_REPORTS,
        Capability.VIEW_DASHBOARDS,
    ),
    UserProfile.VALIDADOR: (
        Capability.VALIDATE_CERTIFICATES,
        Capability.MANAGE_INSTITUTIONAL_FOLLOWUP,
        Capability.PARAMETERIZE_COURSE_RULES,
        Capability.PUBLISH_COURSE_RULES,
        Capability.MANAGE_COURSES_AND_GRADES,
        Capability.VIEW_OPERATIONAL_REPORTS,
        Capability.VIEW_DASHBOARDS,
    ),
    UserProfile.ADMINISTRADOR: (
        Capability.PARAMETERIZE_COURSE_RULES,
        Capability.PUBLISH_COURSE_RULES,
        Capability.MANAGE_COURSES_AND_GRADES,
        Capability.VIEW_OPERATIONAL_REPORTS,
        Capability.VIEW_DASHBOARDS,
        Capability.MANAGE_USERS_AND_DELEGATIONS,
        Capability.VIEW_AUDIT,
        Capability.REPROCESS_TASKS,
    ),
}

# The mapping is intentionally closed and immutable.  Conditional grants are
# allowed only when a later, persisted administrative decision explicitly
# grants them; they are never inherited from the profile defaults.
DEFAULT_CAPABILITIES_BY_PROFILE: Mapping[UserProfile, tuple[Capability, ...]] = MappingProxyType(
    _DEFAULT_CAPABILITIES_BY_PROFILE
)

_CONDITIONAL_CAPABILITIES_BY_PROFILE: dict[UserProfile, frozenset[Capability]] = {
    # The historical matrix classified EXPORT_DATA as conditional for ALUNO.
    # The 2026-11-16 project decision supersedes that classification: a legacy
    # grant must remain fail-closed and never become an authorization path.
    UserProfile.ALUNO: frozenset(),
    UserProfile.VALIDADOR: frozenset(
        {Capability.EXPORT_DATA, Capability.VIEW_AUDIT, Capability.REPROCESS_TASKS}
    ),
    UserProfile.ADMINISTRADOR: frozenset(
        {Capability.EXPORT_DATA, Capability.MANAGE_RETENTION}
    ),
}

CONDITIONAL_CAPABILITIES_BY_PROFILE: Mapping[
    UserProfile, frozenset[Capability]
] = MappingProxyType(_CONDITIONAL_CAPABILITIES_BY_PROFILE)

RESERVED_CAPABILITIES = frozenset(
    {Capability.AUTHORIZE_RETROACTIVE_RECALCULATION}
)

PROFILE_CAPABILITY_COMPATIBILITY: Mapping[UserProfile, frozenset[Capability]] = MappingProxyType(
    {
        profile: frozenset(
            DEFAULT_CAPABILITIES_BY_PROFILE[profile]
        ).union(CONDITIONAL_CAPABILITIES_BY_PROFILE[profile])
        for profile in UserProfile
    }
)

CONDITIONAL_CAPABILITY_DEPENDENCIES: Mapping[Capability, frozenset[Capability]] = MappingProxyType(
    {
        Capability.EXPORT_DATA: frozenset({Capability.VIEW_OPERATIONAL_REPORTS}),
        Capability.REPROCESS_TASKS: frozenset({Capability.VIEW_OPERATIONAL_REPORTS}),
    }
)


def default_capabilities_for_profile(
    profile: UserProfile | None,
) -> tuple[Capability, ...]:
    """Return only the canonical minimum capabilities for a primary profile."""
    if not isinstance(profile, UserProfile):
        return ()
    return DEFAULT_CAPABILITIES_BY_PROFILE[profile]


def is_capability_compatible(profile: UserProfile | None, capability: Capability) -> bool:
    """Return whether a persisted grant is eligible for the target profile."""
    return (
        isinstance(profile, UserProfile)
        and isinstance(capability, Capability)
        and capability in PROFILE_CAPABILITY_COMPATIBILITY[profile]
    )


def capability_grant_class(
    profile: UserProfile | None,
    capability: Capability | str | None,
) -> CapabilityGrantClass | None:
    """Classify a capability without treating the classification as a grant."""
    normalized = _as_capability(capability)
    if normalized is None:
        return None
    if normalized in RESERVED_CAPABILITIES:
        return CapabilityGrantClass.RESERVED
    if not isinstance(profile, UserProfile):
        return None
    if normalized in DEFAULT_CAPABILITIES_BY_PROFILE[profile]:
        return CapabilityGrantClass.DEFAULT
    if normalized in CONDITIONAL_CAPABILITIES_BY_PROFILE[profile]:
        return CapabilityGrantClass.CONDITIONAL
    return CapabilityGrantClass.PROHIBITED


def capability_dependencies(capability: Capability) -> frozenset[Capability]:
    """Return explicit prerequisites for a conditional grant."""
    return CONDITIONAL_CAPABILITY_DEPENDENCIES.get(capability, frozenset())


class AuthorizationDecision(StrEnum):
    ALLOW = "ALLOW"
    DENY = "DENY"


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    actor: UserAccount | None
    required_capability: Capability | str | None
    granted_capabilities: frozenset[Capability | str] | None = None
    course_scope_required: bool = False
    resource_course_id: str | None = None
    granted_course_ids: frozenset[str] | None = None
    ownership_required: bool = False
    resource_owner_user_id: str | None = None


def decide_authorization(request: AuthorizationRequest) -> AuthorizationDecision:
    """Evaluate explicit authorization facts and fail closed on any inconsistency."""
    try:
        if not isinstance(request, AuthorizationRequest):
            return AuthorizationDecision.DENY
        if not _is_known_active_actor(request.actor):
            return AuthorizationDecision.DENY

        required_capability = _as_capability(request.required_capability)
        granted_capabilities = _as_capability_set(request.granted_capabilities)
        if (
            required_capability is None
            or granted_capabilities is None
            or not is_capability_compatible(request.actor.profile, required_capability)
            or required_capability not in granted_capabilities
            or not capability_dependencies(required_capability).issubset(
                granted_capabilities
            )
        ):
            return AuthorizationDecision.DENY

        if not isinstance(request.course_scope_required, bool):
            return AuthorizationDecision.DENY
        if request.course_scope_required and not _course_scope_matches(request):
            return AuthorizationDecision.DENY

        if not isinstance(request.ownership_required, bool):
            return AuthorizationDecision.DENY
        if request.ownership_required and not _ownership_matches(request):
            return AuthorizationDecision.DENY

        return AuthorizationDecision.ALLOW
    except Exception:
        return AuthorizationDecision.DENY


def _is_known_active_actor(actor: UserAccount | None) -> bool:
    return bool(
        isinstance(actor, UserAccount)
        and isinstance(actor.user_id, str)
        and actor.user_id.strip()
        and isinstance(actor.profile, UserProfile)
        and isinstance(actor.status, AccountStatus)
        and actor.status is AccountStatus.ATIVA
        and actor.is_ready_for_local_authentication()
    )


def _as_capability(value: Capability | str | None) -> Capability | None:
    if isinstance(value, Capability):
        return value
    if not isinstance(value, str):
        return None
    try:
        return Capability(value)
    except ValueError:
        return None


def _as_capability_set(
    values: frozenset[Capability | str] | None,
) -> frozenset[Capability] | None:
    if not isinstance(values, frozenset) or not values:
        return None
    normalized = frozenset(_as_capability(value) for value in values)
    if None in normalized:
        return None
    return frozenset(
        capability for capability in normalized if isinstance(capability, Capability)
    )


def _course_scope_matches(request: AuthorizationRequest) -> bool:
    resource_course_id = request.resource_course_id
    granted_course_ids = request.granted_course_ids
    if (
        not isinstance(resource_course_id, str)
        or not resource_course_id.strip()
        or not isinstance(granted_course_ids, frozenset)
        or not granted_course_ids
    ):
        return False
    if any(
        not isinstance(course_id, str) or not course_id.strip()
        for course_id in granted_course_ids
    ):
        return False
    return resource_course_id in granted_course_ids


def _ownership_matches(request: AuthorizationRequest) -> bool:
    actor = request.actor
    resource_owner_user_id = request.resource_owner_user_id
    return bool(
        isinstance(actor, UserAccount)
        and isinstance(resource_owner_user_id, str)
        and resource_owner_user_id.strip()
        and resource_owner_user_id == actor.user_id
    )
