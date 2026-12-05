from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.app.api.auth import get_current_account
from backend.app.domain.accounts import AccountStatus, DuplicateEmailError, UserProfile
from backend.app.domain.accounts import UserAccount
from backend.app.domain.audit import AuditActor
from backend.app.domain.security import MAXIMUM_PASSWORD_LENGTH, MINIMUM_PASSWORD_LENGTH
from backend.app.services.local_identity import (
    CreateLocalIdentityCommand,
    InvalidEmailError,
    InvalidInstitutionalEmailError,
    LocalIdentityService,
    UnsupportedIdentityCapabilityError,
)
from backend.app.services.identity_confirmation import (
    IdentityConfirmationService,
    PUBLIC_CONFIRMATION_MESSAGE,
)
from backend.app.services.privilege_administration import (
    AdministrativePrivilegeState,
    PrivilegeAdministrationService,
    PrivilegeCommand,
    PrivilegeKind,
    PrivilegeOperation,
    PrivilegePermissionError,
    PrivilegeTargetInapplicableError,
    PrivilegeTargetNotFoundError,
    PrivilegeVersionConflictError,
)

router = APIRouter(prefix="/accounts", tags=["accounts"])

PUBLIC_REGISTRATION_FAILURE_DETAIL = (
    "Não foi possível concluir o cadastro com os dados informados. "
    "Confira as informações ou use Entrar se já possuir conta."
)


class CreateLocalIdentityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    email: str = Field(min_length=1)
    plain_password: str = Field(
        min_length=MINIMUM_PASSWORD_LENGTH,
        max_length=MAXIMUM_PASSWORD_LENGTH,
    )
    profile: UserProfile = UserProfile.ALUNO
    request_magic_link: bool = False
    request_mfa: bool = False
    external_directory_name: str | None = None


class AccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: str
    name: str
    email: str
    profile: UserProfile
    status: AccountStatus
    active: bool


class ConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=1)


class ConfirmationConsumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=1, max_length=512)


class NeutralConfirmationResponse(BaseModel):
    message: str


class PendingIdentityResponse(BaseModel):
    account_id: str
    normalized_email: str
    created_at: str
    confirmation_state: str
    is_legacy: bool


class PrivilegeCommandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: PrivilegeOperation
    kind: PrivilegeKind
    value: str = Field(min_length=1, max_length=120)
    replacement_profile: UserProfile | None = None
    can_parameterize_rules: bool | None = None


class AdministrativeCourseDelegationResponse(BaseModel):
    course_id: str
    active: bool
    can_parameterize_rules: bool


class AdministrativePrivilegeStateResponse(BaseModel):
    user_id: str
    name: str
    profile: UserProfile
    status: AccountStatus
    active: bool
    capabilities: list[str]
    course_ids: list[str]
    course_delegations: list[AdministrativeCourseDelegationResponse]
    version: int


def get_local_identity_service(request: Request) -> LocalIdentityService:
    return request.app.state.local_identity_service


def get_identity_confirmation_service(request: Request) -> IdentityConfirmationService:
    return request.app.state.identity_confirmation_service


def _request_origin(request: Request, service: IdentityConfirmationService) -> str:
    direct_ip = request.client.host if request.client else "invalid"
    return service.resolve_origin(
        direct_ip=direct_ip,
        forwarded_for=request.headers.get("X-Forwarded-For"),
    )


def get_privilege_administration_service(
    request: Request,
) -> PrivilegeAdministrationService:
    return request.app.state.privilege_administration_service


def _ensure_admin_account(
    current_account: UserAccount,
    privilege_service: PrivilegeAdministrationService,
) -> None:
    try:
        privilege_service.require_manager(current_account)
    except PrivilegePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def _create_account_response(
    payload: CreateLocalIdentityRequest,
    service: LocalIdentityService,
    *,
    mask_duplicate_email: bool = False,
    audit_actor: AuditActor | None = None,
) -> AccountResponse:
    try:
        account = service.create_local_identity(
            CreateLocalIdentityCommand(**payload.model_dump()),
            audit_actor=audit_actor,
        )
    except DuplicateEmailError as exc:
        if mask_duplicate_email:
            raise HTTPException(
                status_code=400,
                detail=PUBLIC_REGISTRATION_FAILURE_DETAIL,
            ) from exc
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (InvalidInstitutionalEmailError, InvalidEmailError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (UnsupportedIdentityCapabilityError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return AccountResponse.model_validate(account)


@router.post("/local-identity", response_model=AccountResponse, status_code=201)
def create_local_identity(
    payload: CreateLocalIdentityRequest,
    service: LocalIdentityService = Depends(get_local_identity_service),
) -> AccountResponse:
    if payload.profile != UserProfile.ALUNO:
        raise HTTPException(
            status_code=400,
            detail="O cadastro público deste fluxo V0 cria apenas contas de aluno.",
        )
    return _create_account_response(payload, service, mask_duplicate_email=True)


@router.post("/confirmation/request", response_model=NeutralConfirmationResponse)
def request_identity_confirmation(
    payload: ConfirmationRequest,
    request: Request,
    service: IdentityConfirmationService = Depends(get_identity_confirmation_service),
) -> NeutralConfirmationResponse:
    service.request_confirmation(
        email=payload.email,
        origin=_request_origin(request, service),
    )
    return NeutralConfirmationResponse(message=PUBLIC_CONFIRMATION_MESSAGE)


@router.post("/confirmation/confirm", response_model=NeutralConfirmationResponse)
def confirm_identity_email(
    payload: ConfirmationConsumeRequest,
    request: Request,
    service: IdentityConfirmationService = Depends(get_identity_confirmation_service),
) -> NeutralConfirmationResponse:
    service.confirm(token=payload.token, origin=_request_origin(request, service))
    return NeutralConfirmationResponse(
        message="A solicitação foi processada. Você já pode tentar entrar novamente."
    )


@router.get("/admin/pending-confirmations", response_model=list[PendingIdentityResponse])
def list_pending_confirmations(
    current_account: UserAccount = Depends(get_current_account),
    service: IdentityConfirmationService = Depends(get_identity_confirmation_service),
    privilege_service: PrivilegeAdministrationService = Depends(
        get_privilege_administration_service
    ),
) -> list[PendingIdentityResponse]:
    privilege_service.require_manager(current_account)
    return [
        PendingIdentityResponse(
            account_id=item.account_id,
            normalized_email=item.normalized_email,
            created_at=item.created_at.isoformat(),
            confirmation_state=item.confirmation_state.value,
            is_legacy=item.is_legacy,
        )
        for item in service.list_pending_accounts()
    ]


@router.delete(
    "/admin/pending-confirmations/{account_id}",
    response_model=NeutralConfirmationResponse,
)
def delete_pending_confirmation(
    account_id: str,
    current_account: UserAccount = Depends(get_current_account),
    service: IdentityConfirmationService = Depends(get_identity_confirmation_service),
    privilege_service: PrivilegeAdministrationService = Depends(
        get_privilege_administration_service
    ),
) -> NeutralConfirmationResponse:
    privilege_service.require_manager(current_account)
    if not service.delete_eligible_pending_account(account_id):
        raise HTTPException(
            status_code=409,
            detail="A conta pendente não atende aos critérios seguros de exclusão.",
        )
    return NeutralConfirmationResponse(message="Conta pendente excluída com segurança.")


@router.post(
    "/admin/local-identity",
    response_model=AccountResponse,
    status_code=201,
)
def create_privileged_local_identity(
    payload: CreateLocalIdentityRequest,
    current_account: UserAccount = Depends(get_current_account),
    service: LocalIdentityService = Depends(get_local_identity_service),
    privilege_service: PrivilegeAdministrationService = Depends(
        get_privilege_administration_service
    ),
) -> AccountResponse:
    _ensure_admin_account(current_account, privilege_service)

    if payload.profile not in {
        UserProfile.VALIDADOR,
        UserProfile.ADMINISTRADOR,
    }:
        raise HTTPException(
            status_code=400,
            detail=(
                "O provisionamento administrativo deste fluxo V0 cria apenas "
                "contas de validador ou administrador."
            ),
        )

    return _create_account_response(
        payload,
        service,
        audit_actor=AuditActor.user(current_account.user_id),
    )


@router.get(
    "/admin/privileged-identities",
    response_model=list[AccountResponse],
)
def list_privileged_local_identities(
    profile: UserProfile | None = Query(default=None),
    current_account: UserAccount = Depends(get_current_account),
    service: LocalIdentityService = Depends(get_local_identity_service),
    privilege_service: PrivilegeAdministrationService = Depends(
        get_privilege_administration_service
    ),
) -> list[AccountResponse]:
    _ensure_admin_account(current_account, privilege_service)
    try:
        accounts = service.list_privileged_identities(profile)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return [AccountResponse.model_validate(account) for account in accounts]


@router.get(
    "/admin/users/{target_user_id}/privileges",
    response_model=AdministrativePrivilegeStateResponse,
)
def read_administrative_privilege_state(
    target_user_id: str,
    response: Response,
    current_account: UserAccount = Depends(get_current_account),
    service: PrivilegeAdministrationService = Depends(
        get_privilege_administration_service
    ),
) -> AdministrativePrivilegeStateResponse:
    try:
        state = service.read_state(current_account, target_user_id=target_user_id)
    except PrivilegePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except PrivilegeTargetNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PrivilegeTargetInapplicableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    response.headers["ETag"] = f'"{state.version}"'
    return _privilege_state_response(state)


@router.patch(
    "/admin/users/{target_user_id}/privileges",
    response_model=AdministrativePrivilegeStateResponse,
)
def change_administrative_privilege(
    target_user_id: str,
    payload: PrivilegeCommandRequest,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    current_account: UserAccount = Depends(get_current_account),
    service: PrivilegeAdministrationService = Depends(
        get_privilege_administration_service
    ),
) -> AdministrativePrivilegeStateResponse:
    try:
        service.require_manager(current_account)
        expected_version = _required_admin_version(if_match)
        state = service.execute(
            current_account,
            target_user_id=target_user_id,
            expected_version=expected_version,
            command=PrivilegeCommand(**payload.model_dump()),
        )
    except PrivilegePermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except PrivilegeTargetNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PrivilegeTargetInapplicableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PrivilegeVersionConflictError as exc:
        raise HTTPException(
            status_code=412,
            detail={"code": "VERSION_CONFLICT", "message": str(exc)},
        ) from exc
    response.headers["ETag"] = f'"{state.version}"'
    return _privilege_state_response(state)


def _required_admin_version(value: str | None) -> int:
    if value is None:
        raise HTTPException(
            status_code=428,
            detail={
                "code": "PRECONDITION_REQUIRED",
                "message": "Informe If-Match com a versão administrativa.",
            },
        )
    normalized = value.strip()
    if len(normalized) >= 2 and normalized[0] == normalized[-1] == '"':
        normalized = normalized[1:-1]
    try:
        version = int(normalized)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_VERSION", "message": "If-Match inválido."},
        ) from exc
    if version < 1:
        raise HTTPException(
            status_code=400,
            detail={"code": "INVALID_VERSION", "message": "If-Match inválido."},
        )
    return version


def _privilege_state_response(
    state: AdministrativePrivilegeState,
) -> AdministrativePrivilegeStateResponse:
    return AdministrativePrivilegeStateResponse(
        user_id=state.user_id,
        name=state.name,
        profile=state.profile,
        status=state.status,
        active=state.active,
        capabilities=[capability.value for capability in state.capabilities],
        course_ids=list(state.course_ids),
        course_delegations=[
            AdministrativeCourseDelegationResponse(
                course_id=delegation.course_id,
                active=delegation.active,
                can_parameterize_rules=delegation.can_parameterize_rules,
            )
            for delegation in state.course_delegations
        ],
        version=state.version,
    )
