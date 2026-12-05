from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
import unittest
from typing import cast

from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.authorization import (
    AuthorizationDecision,
    AuthorizationRequest,
    Capability,
    CapabilityGrantClass,
    CONDITIONAL_CAPABILITIES_BY_PROFILE,
    RESERVED_CAPABILITIES,
    capability_grant_class,
    default_capabilities_for_profile,
    decide_authorization,
    is_capability_compatible,
)


EXPECTED_CAPABILITIES = {
    "SUBMIT_OWN_CERTIFICATES",
    "VALIDATE_CERTIFICATES",
    "MANAGE_INSTITUTIONAL_FOLLOWUP",
    "PARAMETERIZE_COURSE_RULES",
    "PUBLISH_COURSE_RULES",
    "MANAGE_COURSES_AND_GRADES",
    "VIEW_OPERATIONAL_REPORTS",
    "EXPORT_DATA",
    "VIEW_DASHBOARDS",
    "MANAGE_USERS_AND_DELEGATIONS",
    "VIEW_AUDIT",
    "REPROCESS_TASKS",
    "MANAGE_RETENTION",
    "AUTHORIZE_RETROACTIVE_RECALCULATION",
}


def _active_account(profile: UserProfile = UserProfile.VALIDADOR) -> UserAccount:
    now = datetime.now(UTC)
    return UserAccount(
        user_id="usuario-1",
        name="Usuario",
        email="usuario@example.test",
        profile=profile,
        password_hash="hash-presente",
        status=AccountStatus.ATIVA,
        active=True,
        created_at=now,
        updated_at=now,
    )


class AuthorizationPolicyTests(unittest.TestCase):
    def test_catalog_is_closed_and_contains_exactly_fourteen_capabilities(self) -> None:
        """V1-H043/RNF; matriz CAT-01: catálogo canônico sem aliases ou extras."""
        self.assertEqual({capability.value for capability in Capability}, EXPECTED_CAPABILITIES)
        self.assertEqual(len(Capability), 14)

    def test_profile_defaults_match_the_approved_3_8_9_collections(self) -> None:
        self.assertEqual(
            default_capabilities_for_profile(UserProfile.ALUNO),
            (
                Capability.SUBMIT_OWN_CERTIFICATES,
                Capability.VIEW_OPERATIONAL_REPORTS,
                Capability.VIEW_DASHBOARDS,
            ),
        )
        self.assertEqual(
            default_capabilities_for_profile(UserProfile.VALIDADOR),
            (
                Capability.VALIDATE_CERTIFICATES,
                Capability.MANAGE_INSTITUTIONAL_FOLLOWUP,
                Capability.PARAMETERIZE_COURSE_RULES,
                Capability.PUBLISH_COURSE_RULES,
                Capability.MANAGE_COURSES_AND_GRADES,
                Capability.VIEW_OPERATIONAL_REPORTS,
                Capability.VIEW_DASHBOARDS,
            ),
        )
        self.assertEqual(
            default_capabilities_for_profile(UserProfile.ADMINISTRADOR),
            (
                Capability.PARAMETERIZE_COURSE_RULES,
                Capability.PUBLISH_COURSE_RULES,
                Capability.MANAGE_COURSES_AND_GRADES,
                Capability.VIEW_OPERATIONAL_REPORTS,
                Capability.VIEW_DASHBOARDS,
                Capability.MANAGE_USERS_AND_DELEGATIONS,
                Capability.VIEW_AUDIT,
                Capability.REPROCESS_TASKS,
            ),
        )

    def test_profile_capability_matrix_classifies_all_capabilities(self) -> None:
        self.assertEqual(
            capability_grant_class(UserProfile.ALUNO, Capability.EXPORT_DATA),
            CapabilityGrantClass.PROHIBITED,
        )
        self.assertEqual(
            capability_grant_class(UserProfile.VALIDADOR, Capability.VIEW_AUDIT),
            CapabilityGrantClass.CONDITIONAL,
        )
        self.assertEqual(
            capability_grant_class(UserProfile.ADMINISTRADOR, Capability.VIEW_AUDIT),
            CapabilityGrantClass.DEFAULT,
        )
        self.assertEqual(
            capability_grant_class(UserProfile.VALIDADOR, Capability.MANAGE_RETENTION),
            CapabilityGrantClass.PROHIBITED,
        )
        self.assertEqual(
            capability_grant_class(
                UserProfile.ADMINISTRADOR,
                Capability.AUTHORIZE_RETROACTIVE_RECALCULATION,
            ),
            CapabilityGrantClass.RESERVED,
        )
        self.assertEqual(
            set(CONDITIONAL_CAPABILITIES_BY_PROFILE[UserProfile.ADMINISTRADOR]),
            {Capability.EXPORT_DATA, Capability.MANAGE_RETENTION},
        )
        self.assertEqual(
            RESERVED_CAPABILITIES,
            frozenset({Capability.AUTHORIZE_RETROACTIVE_RECALCULATION}),
        )
        for profile in UserProfile:
            for capability in Capability:
                with self.subTest(profile=profile, capability=capability):
                    expected = (
                        CapabilityGrantClass.DEFAULT
                        if capability in default_capabilities_for_profile(profile)
                        else CapabilityGrantClass.CONDITIONAL
                        if capability in CONDITIONAL_CAPABILITIES_BY_PROFILE[profile]
                        else CapabilityGrantClass.RESERVED
                        if capability in RESERVED_CAPABILITIES
                        else CapabilityGrantClass.PROHIBITED
                    )
                    self.assertEqual(
                        capability_grant_class(profile, capability), expected
                    )
                    self.assertEqual(
                        is_capability_compatible(profile, capability),
                        expected
                        in {
                            CapabilityGrantClass.DEFAULT,
                            CapabilityGrantClass.CONDITIONAL,
                        },
                    )

    def test_profile_capability_matrix_rejects_cross_grants_and_retroactive_recalculation(self) -> None:
        self.assertTrue(
            is_capability_compatible(UserProfile.ALUNO, Capability.SUBMIT_OWN_CERTIFICATES)
        )
        self.assertTrue(
            is_capability_compatible(UserProfile.VALIDADOR, Capability.MANAGE_INSTITUTIONAL_FOLLOWUP)
        )
        self.assertTrue(
            is_capability_compatible(UserProfile.ADMINISTRADOR, Capability.MANAGE_USERS_AND_DELEGATIONS)
        )
        self.assertFalse(
            is_capability_compatible(UserProfile.ALUNO, Capability.VALIDATE_CERTIFICATES)
        )
        self.assertFalse(
            is_capability_compatible(
                UserProfile.ADMINISTRADOR,
                Capability.AUTHORIZE_RETROACTIVE_RECALCULATION,
            )
        )
        self.assertFalse(
            is_capability_compatible(UserProfile.ALUNO, Capability.EXPORT_DATA)
        )

    def test_incompatible_profile_denies_even_when_a_grant_is_supplied(self) -> None:
        self.assertEqual(
            decide_authorization(
                AuthorizationRequest(
                    actor=_active_account(UserProfile.ALUNO),
                    required_capability=Capability.VALIDATE_CERTIFICATES,
                    granted_capabilities=frozenset({Capability.VALIDATE_CERTIFICATES}),
                )
            ),
            AuthorizationDecision.DENY,
        )

    def test_conditional_dependency_is_required_at_authorization_time(self) -> None:
        self.assertEqual(
            decide_authorization(
                AuthorizationRequest(
                    actor=_active_account(UserProfile.VALIDADOR),
                    required_capability=Capability.EXPORT_DATA,
                    granted_capabilities=frozenset({Capability.EXPORT_DATA}),
                )
            ),
            AuthorizationDecision.DENY,
        )
        self.assertEqual(
            decide_authorization(
                AuthorizationRequest(
                    actor=_active_account(UserProfile.VALIDADOR),
                    required_capability=Capability.EXPORT_DATA,
                    granted_capabilities=frozenset(
                        {
                            Capability.EXPORT_DATA,
                            Capability.VIEW_OPERATIONAL_REPORTS,
                        }
                    ),
                )
            ),
            AuthorizationDecision.ALLOW,
        )

    def test_allows_only_when_required_capability_is_explicitly_granted(self) -> None:
        """V1-H043/RNF; matriz POL-01/POL-09: grants explícitos permitem."""
        account = _active_account()

        self.assertEqual(
            decide_authorization(
                AuthorizationRequest(
                    actor=account,
                    required_capability=Capability.VIEW_DASHBOARDS,
                    granted_capabilities=frozenset({Capability.VIEW_DASHBOARDS}),
                )
            ),
            AuthorizationDecision.ALLOW,
        )
        self.assertEqual(
            decide_authorization(
                AuthorizationRequest(
                    actor=account,
                    required_capability=Capability.PARAMETERIZE_COURSE_RULES,
                    granted_capabilities=frozenset(
                        {Capability.PARAMETERIZE_COURSE_RULES}
                    ),
                    course_scope_required=True,
                    resource_course_id="curso-1",
                    granted_course_ids=frozenset({"curso-1"}),
                )
            ),
            AuthorizationDecision.ALLOW,
        )

    def test_denies_absent_inactive_unready_or_unknown_actor(self) -> None:
        """V1-H043/RNF; matriz POL-02/POL-03/POL-04: ator inválido nega."""
        active = _active_account()
        requests = (
            None,
            replace(active, active=False),
            replace(active, status=AccountStatus.INATIVA),
            replace(active, password_hash=None),
            replace(active, profile=None),
            replace(active, profile=cast(UserProfile, "SUPERADMIN")),
        )

        for actor in requests:
            with self.subTest(actor=actor):
                self.assertEqual(
                    decide_authorization(
                        AuthorizationRequest(
                            actor=actor,
                            required_capability=Capability.VIEW_AUDIT,
                            granted_capabilities=frozenset({Capability.VIEW_AUDIT}),
                        )
                    ),
                    AuthorizationDecision.DENY,
                )

    def test_denies_missing_unknown_or_ungranted_capability(self) -> None:
        """V1-H043/RNF; matriz POL-05/POL-06: capacidade inconsistente nega."""
        account = _active_account()
        requests = (
            AuthorizationRequest(actor=account, required_capability=None),
            AuthorizationRequest(actor=account, required_capability="*"),
            AuthorizationRequest(actor=account, required_capability="SUPER_CAPABILITY"),
            AuthorizationRequest(
                actor=account,
                required_capability=Capability.VIEW_AUDIT,
                granted_capabilities=None,
            ),
            AuthorizationRequest(
                actor=account,
                required_capability=Capability.VIEW_AUDIT,
                granted_capabilities=frozenset(),
            ),
            AuthorizationRequest(
                actor=account,
                required_capability=Capability.VIEW_AUDIT,
                granted_capabilities=frozenset({Capability.EXPORT_DATA}),
            ),
            AuthorizationRequest(
                actor=account,
                required_capability=Capability.VIEW_AUDIT,
                granted_capabilities=frozenset({cast(Capability, "SUPER_CAPABILITY")}),
            ),
        )

        for request in requests:
            with self.subTest(request=request):
                self.assertEqual(
                    decide_authorization(request),
                    AuthorizationDecision.DENY,
                )

    def test_denies_missing_malformed_or_mismatched_course_scope(self) -> None:
        """V1-H043/RNF; matriz POL-07/POL-08: escopo de curso falha fechado."""
        account = _active_account()
        base = {
            "actor": account,
            "required_capability": Capability.PARAMETERIZE_COURSE_RULES,
            "granted_capabilities": frozenset({Capability.PARAMETERIZE_COURSE_RULES}),
            "course_scope_required": True,
        }
        requests = (
            AuthorizationRequest(**base),
            AuthorizationRequest(**base, resource_course_id="curso-1"),
            AuthorizationRequest(
                **base,
                resource_course_id="curso-1",
                granted_course_ids=frozenset(),
            ),
            AuthorizationRequest(
                **base,
                resource_course_id="curso-1",
                granted_course_ids=frozenset({"curso-2"}),
            ),
            AuthorizationRequest(
                **base,
                resource_course_id=" ",
                granted_course_ids=frozenset({" "}),
            ),
        )

        for request in requests:
            with self.subTest(request=request):
                self.assertEqual(
                    decide_authorization(request),
                    AuthorizationDecision.DENY,
                )

    def test_requires_explicit_matching_owner_when_ownership_is_enabled(self) -> None:
        """V1-H044/RNF-011: ownership ausente ou divergente falha fechado."""
        account = _active_account(UserProfile.ALUNO)
        base = {
            "actor": account,
            "required_capability": Capability.SUBMIT_OWN_CERTIFICATES,
            "granted_capabilities": frozenset(
                {Capability.SUBMIT_OWN_CERTIFICATES}
            ),
            "ownership_required": True,
        }

        self.assertEqual(
            decide_authorization(
                AuthorizationRequest(
                    **base,
                    resource_owner_user_id=account.user_id,
                )
            ),
            AuthorizationDecision.ALLOW,
        )
        for owner_user_id in (None, "", "outro-aluno"):
            with self.subTest(owner_user_id=owner_user_id):
                self.assertEqual(
                    decide_authorization(
                        AuthorizationRequest(
                            **base,
                            resource_owner_user_id=owner_user_id,
                        )
                    ),
                    AuthorizationDecision.DENY,
                )


if __name__ == "__main__":
    unittest.main()
