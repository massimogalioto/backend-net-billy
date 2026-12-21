"""Minimal CRM authorization-code exchange with PKCE S256."""
import base64
import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException

from auth_service import APPLICATION_ROLES
from database_service import ConfigurationError, _connection

CRM_AUDIENCE = "net-billy-crm"


def _configured(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ConfigurationError(f"{name} non configurato")
    return value


def _redirect_uris() -> frozenset[str]:
    values = frozenset(item.strip() for item in _configured("CORE_SSO_CRM_REDIRECT_URIS").split(",") if item.strip())
    if not values:
        raise ConfigurationError("CORE_SSO_CRM_REDIRECT_URIS non configurato")
    return values


def _code_ttl_seconds() -> int:
    try:
        value = int(os.getenv("CORE_SSO_CODE_TTL_SECONDS", "90"))
    except ValueError as error:
        raise ConfigurationError("CORE_SSO_CODE_TTL_SECONDS non valido") from error
    if not 60 <= value <= 120:
        raise ConfigurationError("CORE_SSO_CODE_TTL_SECONDS deve essere compreso tra 60 e 120")
    return value


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _client_credentials(authorization: str | None) -> tuple[str, str]:
    if not authorization or not authorization.startswith("Basic "):
        raise HTTPException(status_code=401, detail="Client CRM non autenticato")
    try:
        decoded = base64.b64decode(authorization[6:], validate=True).decode("utf-8")
        client_id, client_secret = decoded.split(":", 1)
    except (ValueError, UnicodeDecodeError) as error:
        raise HTTPException(status_code=401, detail="Client CRM non autenticato") from error
    expected_secret = _configured("CORE_SSO_CRM_CLIENT_SECRET")
    if not (secrets.compare_digest(client_id, CRM_AUDIENCE) and
            secrets.compare_digest(client_secret, expected_secret)):
        raise HTTPException(status_code=401, detail="Client CRM non autenticato")
    return client_id, client_secret


def issue_crm_code(*, session_token: str | None, redirect_uri: str, state: str,
                   code_challenge: str, code_challenge_method: str) -> str:
    if not session_token:
        raise HTTPException(status_code=401, detail="Autenticazione richiesta")
    if redirect_uri not in _redirect_uris():
        raise HTTPException(status_code=400, detail="Redirect URI non autorizzata")
    if code_challenge_method != "S256":
        raise HTTPException(status_code=400, detail="PKCE S256 obbligatorio")
    code = secrets.token_urlsafe(48)
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=_code_ttl_seconds())
    with _connection() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO crm_authorization_codes
                   (code_hash, client_id, redirect_uri, code_challenge,
                    code_challenge_method, state, user_id, auth_session_id, expires_at)
               SELECT %s, %s, %s, %s, 'S256', %s, u.id, a.id, %s
               FROM auth_sessions a
               JOIN users u ON u.id = a.user_id
               JOIN tenants t ON t.id = u.tenant_id
               WHERE a.token_hash = %s AND a.revoked_at IS NULL AND a.expires_at > NOW()
                 AND u.is_active = TRUE AND t.status = 'active'
                 AND u.role = ANY(%s)
               RETURNING id""",
            (_digest(code), CRM_AUDIENCE, redirect_uri,
             code_challenge, state, expires_at, _digest(session_token), list(APPLICATION_ROLES)),
        )
        if cur.fetchone() is None:
            raise HTTPException(status_code=401, detail="Autenticazione richiesta")
    return code


def exchange_crm_code(*, authorization: str | None, code: str,
                      code_verifier: str, redirect_uri: str) -> dict[str, str]:
    client_id, _ = _client_credentials(authorization)
    if redirect_uri not in _redirect_uris():
        raise HTTPException(status_code=400, detail="Redirect URI non autorizzata")
    challenge = _pkce_challenge(code_verifier)
    with _connection() as conn, conn.cursor() as cur:
        cur.execute(
            """WITH eligible AS (
                   SELECT c.id
                   FROM crm_authorization_codes c
                   JOIN auth_sessions a ON a.id = c.auth_session_id
                   JOIN users u ON u.id = c.user_id AND u.id = a.user_id
                   JOIN tenants t ON t.id = u.tenant_id
                   WHERE c.code_hash = %s AND c.client_id = %s
                     AND c.redirect_uri = %s AND c.code_challenge = %s
                     AND c.code_challenge_method = 'S256'
                     AND c.consumed_at IS NULL AND c.expires_at > NOW()
                     AND a.revoked_at IS NULL AND a.expires_at > NOW()
                     AND u.is_active = TRUE AND t.status = 'active'
                     AND u.role = ANY(%s)
               ), consumed AS (
                   UPDATE crm_authorization_codes c
                   SET consumed_at = NOW()
                   FROM eligible e
                   WHERE c.id = e.id AND c.consumed_at IS NULL
                   RETURNING c.user_id
               )
               SELECT u.id AS user_id, u.tenant_id, u.role
               FROM consumed c JOIN users u ON u.id = c.user_id""",
            (_digest(code), client_id, redirect_uri, challenge, list(APPLICATION_ROLES)),
        )
        row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=400, detail="Codice di autorizzazione non valido")
    return {"user_id": str(row["user_id"]), "tenant_id": str(row["tenant_id"]),
            "role": row["role"]}
