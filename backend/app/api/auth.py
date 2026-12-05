from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.app.domain.accounts import AccountStatus, UserAccount, UserProfile
from backend.app.domain.security import (
    MAXIMUM_PASSWORD_LENGTH,
    MINIMUM_PASSWORD_LENGTH,
    PasswordPolicyError,
)
from backend.app.infrastructure.repositories import UserAccountRepository
from backend.app.services.authentication import (
    AuthenticateLocalAccountCommand,
    InactiveAccountError,
    InvalidCredentialsError,
    LocalAuthenticationService,
)
from backend.app.services.identity_confirmation import (
    ConfirmationRequiredError,
    IdentityConfirmationService,
)
from backend.app.services.sessions import (
    SESSION_COOKIE_NAME,
    InvalidSessionError,
    SignedSessionService,
)
from backend.app.services.password_recovery import (
    InvalidPasswordRecoveryTokenError,
    PASSWORD_RECOVERY_RESPONSE_MESSAGE,
    PasswordRecoveryService,
    RequestPasswordRecoveryCommand,
    ResetPasswordCommand,
)

router = APIRouter(prefix="/auth", tags=["auth"])

PROFILE_REDIRECTS: dict[UserProfile, str] = {
    UserProfile.ALUNO: "/aluno",
    UserProfile.VALIDADOR: "/validador",
    UserProfile.ADMINISTRADOR: "/admin",
}


class LoginRequest(BaseModel):
    email: str = Field(min_length=1)
    plain_password: str = Field(min_length=1)


class PasswordRecoveryRequest(BaseModel):
    email: str = Field(min_length=1)


class PasswordRecoveryResetRequest(BaseModel):
    token: str = Field(min_length=1)
    plain_password: str = Field(
        min_length=MINIMUM_PASSWORD_LENGTH,
        max_length=MAXIMUM_PASSWORD_LENGTH,
    )


class OperationMessageResponse(BaseModel):
    message: str


class AuthenticatedAccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: str
    name: str
    email: str
    profile: UserProfile
    status: AccountStatus
    active: bool
    redirect_to: str


class CurrentAccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: str
    name: str
    email: str
    profile: UserProfile
    status: AccountStatus
    active: bool


def get_local_authentication_service(request: Request) -> LocalAuthenticationService:
    return request.app.state.local_authentication_service


def get_session_service(request: Request) -> SignedSessionService:
    return request.app.state.session_service


def get_user_account_repository(request: Request) -> UserAccountRepository:
    return request.app.state.user_account_repository


def get_password_recovery_service(request: Request) -> PasswordRecoveryService:
    return request.app.state.password_recovery_service


def get_identity_confirmation_service(request: Request) -> IdentityConfirmationService:
    return request.app.state.identity_confirmation_service


def get_session_cookie_secure(request: Request) -> bool:
    return bool(request.app.state.session_cookie_secure)


def _redirect_for(account: UserAccount) -> str:
    if account.profile is None:
        raise HTTPException(status_code=403, detail="Conta sem perfil de acesso.")
    return PROFILE_REDIRECTS[account.profile]


def get_current_account(
    request: Request,
    response: Response,
    session_service: SignedSessionService = Depends(get_session_service),
    repository: UserAccountRepository = Depends(get_user_account_repository),
    identity_service: IdentityConfirmationService = Depends(
        get_identity_confirmation_service
    ),
) -> UserAccount:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token is None:
        raise HTTPException(status_code=401, detail="Sessão autenticada ausente.")

    try:
        session = session_service.verify_session_token(token)
    except InvalidSessionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    account = repository.get(session.user_id)
    if account is None or not account.is_ready_for_local_authentication():
        raise HTTPException(status_code=401, detail="Sessão autenticada inválida.")

    decision = identity_service.authentication_decision(account)
    legacy_pre_cutover_cookie = (
        decision.eligible
        and decision.state.value == "DESCONHECIDO"
        and session.identity_version == 0
    )
    if not decision.eligible or (
        session.identity_version != decision.identity_version
        and not legacy_pre_cutover_cookie
    ):
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        raise HTTPException(status_code=401, detail="Sessão autenticada inválida.")

    return account


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    authentication_service: LocalAuthenticationService = Depends(
        get_local_authentication_service
    ),
    session_service: SignedSessionService = Depends(get_session_service),
) -> JSONResponse:
    try:
        account = authentication_service.authenticate(
            AuthenticateLocalAccountCommand(**payload.model_dump())
        )
    except (InvalidCredentialsError, InactiveAccountError, ConfirmationRequiredError) as exc:
        raise HTTPException(status_code=401, detail="E-mail ou senha inválidos.") from exc

    redirect_to = _redirect_for(account)
    response_body = AuthenticatedAccountResponse(
        user_id=account.user_id,
        name=account.name,
        email=account.email,
        profile=account.profile,
        status=account.status,
        active=account.active,
        redirect_to=redirect_to,
    ).model_dump(mode="json")

    response = JSONResponse(response_body)
    identity_service = get_identity_confirmation_service(request)
    identity_version = identity_service.authentication_decision(account).identity_version
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_service.create_session_token(
            account.user_id,
            identity_version=identity_version,
        ),
        max_age=session_service.ttl_seconds,
        httponly=True,
        samesite="lax",
        secure=get_session_cookie_secure(request),
        path="/",
    )
    return response


@router.post("/logout", response_model=OperationMessageResponse)
def logout(request: Request) -> JSONResponse:
    response = JSONResponse({"message": "Sessão local do SGI encerrada."})
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=get_session_cookie_secure(request),
    )
    return response


@router.get("/me", response_model=CurrentAccountResponse)
def read_current_account(
    current_account: UserAccount = Depends(get_current_account),
) -> CurrentAccountResponse:
    return CurrentAccountResponse(
        user_id=current_account.user_id,
        name=current_account.name,
        email=current_account.email,
        profile=current_account.profile,
        status=current_account.status,
        active=current_account.active,
    )


@router.post("/password-recovery/request", response_model=OperationMessageResponse)
def request_password_recovery(
    payload: PasswordRecoveryRequest,
    password_recovery_service: PasswordRecoveryService = Depends(
        get_password_recovery_service
    ),
) -> OperationMessageResponse:
    password_recovery_service.request_password_recovery(
        RequestPasswordRecoveryCommand(email=payload.email)
    )
    return OperationMessageResponse(message=PASSWORD_RECOVERY_RESPONSE_MESSAGE)


@router.post("/password-recovery/reset", response_model=OperationMessageResponse)
def reset_password(
    payload: PasswordRecoveryResetRequest,
    password_recovery_service: PasswordRecoveryService = Depends(
        get_password_recovery_service
    ),
) -> OperationMessageResponse:
    try:
        password_recovery_service.reset_password(
            ResetPasswordCommand(
                token=payload.token,
                plain_password=payload.plain_password,
            )
        )
    except InvalidPasswordRecoveryTokenError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except PasswordPolicyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return OperationMessageResponse(
        message="Senha da conta local do SGI redefinida com sucesso."
    )
