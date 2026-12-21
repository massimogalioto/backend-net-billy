from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel

from database_service import _connection
from sso_service import authenticate_crm_client

router = APIRouter(prefix="/internal/crm/v1", tags=["crm-internal"])


class OperatorIdentityResponse(BaseModel):
    id: UUID
    tenant_id: UUID
    role: str
    is_active: bool


@router.get("/operators/{operator_id}", response_model=OperatorIdentityResponse)
def get_operator(
    operator_id: UUID,
    tenant_id: UUID = Query(),
    authorization: str | None = Header(default=None),
) -> OperatorIdentityResponse:
    authenticate_crm_client(authorization)
    with _connection() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT id, tenant_id, role, is_active
               FROM users
               WHERE id = %s AND tenant_id = %s
               LIMIT 1""",
            (operator_id, tenant_id),
        )
        row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Operatore non trovato")
    return OperatorIdentityResponse.model_validate(row)
