import re
from fastapi import APIRouter, Cookie, Depends, Header, Response
from pydantic import BaseModel, Field, validator
from auth_service import SESSION_COOKIE, auth_payload, current_user, login, logout, register, set_session_cookie
from sso_service import exchange_crm_code, issue_crm_code

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginInput(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1024)


class RegisterInput(BaseModel):
    company_name: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=1024)

    @validator("company_name", "name")
    def required_text(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Campo obbligatorio")
        return value

    @validator("email")
    def normalized_email(cls, value):
        value = value.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Email non valida")
        return value


class CrmAuthorizationInput(BaseModel):
    redirect_uri: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=1, max_length=512)
    code_challenge: str = Field(min_length=43, max_length=43, pattern=r"^[A-Za-z0-9_-]+$")
    code_challenge_method: str


class CrmTokenInput(BaseModel):
    code: str = Field(min_length=1, max_length=256)
    code_verifier: str = Field(min_length=43, max_length=128, pattern=r"^[A-Za-z0-9._~-]+$")
    redirect_uri: str = Field(min_length=1, max_length=2048)


@router.post("/login")
def auth_login(payload: LoginInput, response: Response):
    user, token = login(payload.email, payload.password)
    set_session_cookie(response, token)
    return auth_payload(user)


@router.post("/register", status_code=201)
def auth_register(payload: RegisterInput, response: Response):
    user, token = register(company_name=payload.company_name, name=payload.name,
                           email=payload.email, password=payload.password)
    set_session_cookie(response, token)
    return auth_payload(user)


@router.post("/logout", status_code=204)
def auth_logout(response: Response, session_token: str | None = Cookie(default=None, alias=SESSION_COOKIE)):
    logout(response, session_token)


@router.get("/me")
def auth_me(user=Depends(current_user)):
    return auth_payload(user)


@router.post("/authorize-crm")
def authorize_crm(
    payload: CrmAuthorizationInput,
    session_token: str | None = Cookie(default=None, alias=SESSION_COOKIE),
):
    code = issue_crm_code(
        session_token=session_token,
        redirect_uri=payload.redirect_uri,
        state=payload.state,
        code_challenge=payload.code_challenge,
        code_challenge_method=payload.code_challenge_method,
    )
    return {"code": code, "state": payload.state, "redirect_uri": payload.redirect_uri}


@router.post("/token")
def crm_token(payload: CrmTokenInput, authorization: str | None = Header(default=None)):
    return exchange_crm_code(
        authorization=authorization,
        code=payload.code,
        code_verifier=payload.code_verifier,
        redirect_uri=payload.redirect_uri,
    )
