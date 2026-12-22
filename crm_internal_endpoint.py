from uuid import UUID

from fastapi import APIRouter, File, Header, HTTPException, Query, UploadFile
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from bill_document import BillDocumentError, prepare_bill_pdf
from bolletta_extraction import extract_bolletta
from database_service import _connection
from scaledown_provider import ScaleDownConfigurationError, ScaleDownError, ScaleDownTimeoutError
from sso_service import authenticate_crm_client

router = APIRouter(prefix="/internal/crm/v1", tags=["crm-internal"])


class OperatorIdentityResponse(BaseModel):
    id: UUID
    tenant_id: UUID
    role: str
    is_active: bool


class BillExtractionResponse(BaseModel):
    holder_name: str | None = None
    fiscal_code: str | None = None
    vat_number: str | None = None
    supply_code: str | None = None
    supply_type: str | None = None
    address: str | None = None
    city: str | None = None
    annual_consumption: float | None = None
    power_kw: float | None = None
    supplier: str | None = None
    customer_type: str | None = None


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


@router.post("/bills/extract", response_model=BillExtractionResponse)
async def extract_bill_for_crm(
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
) -> BillExtractionResponse:
    authenticate_crm_client(authorization)
    filename = (file.filename or "").lower()
    try:
        if filename.endswith(".pdf"):
            content = await run_in_threadpool(prepare_bill_pdf, file, None)
        elif filename.endswith((".jpg", ".jpeg")):
            content = await run_in_threadpool(prepare_bill_pdf, None, [file])
        else:
            raise HTTPException(status_code=415, detail="Formato documento non supportato")
        extracted = await run_in_threadpool(extract_bolletta, content)
    except BillDocumentError as error:
        raise HTTPException(status_code=error.status_code, detail=error.detail) from error
    except ScaleDownConfigurationError as error:
        raise HTTPException(status_code=503, detail="Servizio di estrazione non disponibile") from error
    except ScaleDownTimeoutError as error:
        raise HTTPException(status_code=504, detail="Timeout durante l'estrazione del documento") from error
    except ScaleDownError as error:
        raise HTTPException(status_code=502, detail="Estrazione del documento non riuscita") from error
    supply_type = {"Luce": "luce", "Gas": "gas"}.get(extracted.get("tipo_fornitura"))
    customer_type = {
        "Residenziale": "domestico", "Business": "business",
    }.get(extracted.get("tipologia_cliente"))
    return BillExtractionResponse(
        holder_name=extracted.get("cliente"),
        fiscal_code=extracted.get("codice_fiscale"),
        vat_number=extracted.get("partita_iva"),
        supply_code=extracted.get("pod"),
        supply_type=supply_type,
        address=extracted.get("indirizzo"),
        city=extracted.get("comune"),
        annual_consumption=extracted.get("consumo_annuo"),
        power_kw=extracted.get("potenza_kw"),
        supplier=extracted.get("fornitore"),
        customer_type=customer_type,
    )
