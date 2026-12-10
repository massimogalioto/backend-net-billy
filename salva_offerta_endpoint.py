from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError, root_validator, validator
from database_service import ConfigurationError, find_duplicate_cte_offer, insert_offer
from fastapi.responses import JSONResponse
from storage_service import delete_pdf, upload_cte_pdf
from auth_service import CurrentUser, current_user
from plan_service import UsageLimitError, ensure_active_cte_capacity
from cte_extraction import normalize_variable_spread
from economic_model import EconomicDetails, normalize_structured_payload
import logging
import math
import base64
import binascii

logger = logging.getLogger("uvicorn.error")

router = APIRouter()

class CtePdfInput(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=1, max_length=35_000_000)

class OffertaInput(BaseModel):
    fornitore: str
    nome_offerta: str
    tipologia_cliente: str
    tariffa: str
    prezzo_kwh: float | None = None
    spread: float | None = None
    costo_fisso: float | None = None
    index_coefficient: float = 1
    loss_coefficient: float = 1
    additional_unit_cost: float = 0
    economic_details: dict = Field(default_factory=dict)
    validita: str | None = None
    valid_from: str | None = None
    valid_until: str | None = None
    fonte_cte: str | None = None
    vincoli: str | None = None
    notes: str | None = None
    tipo_fornitura: str
    min_power_kw: float | None = Field(default=None, ge=0)
    max_power_kw: float | None = Field(default=None, ge=0)
    cte_pdf: CtePdfInput | None = None
    cte_retry_token: str | None = Field(default=None, max_length=200)

    @root_validator(pre=True)
    def generic_validity_is_expiry(cls, values):
        values = dict(values)
        values["spread"] = normalize_variable_spread(values.get("tariffa"), values.get("spread"))
        legacy_validity = values.get("validita")
        if legacy_validity and not values.get("valid_from") and not values.get("valid_until"):
            values["valid_until"] = legacy_validity
            values["validita"] = None
        return values

    @root_validator(skip_on_failure=True)
    def normalize_verified_economics(cls, values):
        normalized = normalize_structured_payload(values)
        for field in ("prezzo_kwh", "spread", "index_coefficient", "loss_coefficient",
                      "additional_unit_cost", "economic_details"):
            values[field] = normalized[field]
        return values

    @validator("tipo_fornitura", pre=True)
    def normalize_supply_type(cls, value):
        normalized = str(value).strip().lower() if value is not None else ""
        if normalized == "luce":
            return "Luce"
        if normalized == "gas":
            return "Gas"
        raise ValueError("Campo obbligatorio o non riconosciuto")

    @validator("prezzo_kwh", "spread", "costo_fisso", "index_coefficient",
               "loss_coefficient", "additional_unit_cost")
    def finite_economic_value(cls, value):
        if value is not None and not math.isfinite(value):
            raise ValueError("Valore economico non valido")
        return value

    @validator("index_coefficient", "loss_coefficient")
    def positive_coefficient(cls, value):
        if value <= 0:
            raise ValueError("Coefficiente economico non valido")
        return value

    @validator("economic_details")
    def validate_economic_details(cls, value):
        if value:
            EconomicDetails.model_validate(value)
        return value

    @validator("prezzo_kwh", always=True)
    def fixed_offer_requires_price(cls, value, values):
        tariff = str(values.get("tariffa") or "").strip().lower()
        if tariff == "fisso" and value is None:
            raise ValueError("Una tariffa Fisso richiede un prezzo valido")
        return value


def _validation_error(payload: dict, error: ValidationError):
    errors = []
    for item in error.errors():
        field = str(item["loc"][-1])
        message = ("Prezzo fisso obbligatorio e valido" if field == "prezzo_kwh"
                   else "Campo obbligatorio o non riconosciuto")
        errors.append({"field": field, "message": message})
    extracted_data = {key: value for key, value in payload.items()
                      if key not in {"cte_pdf", "cte_retry_token", "tenant_id"}}
    return JSONResponse(status_code=422, content={
        "status": "validation_error",
        "message": ("Tipo fornitura non riconosciuto" if any(
            item["field"] == "tipo_fornitura" for item in errors
        ) else "Prezzo fisso obbligatorio e valido" if any(
            item["field"] == "prezzo_kwh" for item in errors
        ) else "Dati CTE non validi"),
        "errors": errors,
        "extracted_data": extracted_data,
    })


def _validated_offer(payload: dict | OffertaInput):
    if isinstance(payload, OffertaInput):
        return payload
    try:
        return OffertaInput(**payload)
    except ValidationError as error:
        return _validation_error(payload, error)


@router.post("/normalizza-offerta", summary="Valida e normalizza un'offerta CTE senza salvarla")
def normalizza(payload: dict, user: CurrentUser = Depends(current_user)):
    """Use the save contract for a side-effect-free economic preview.

    The authenticated dependency intentionally remains in place: this endpoint is
    part of the operator workflow, even though it neither reads nor writes tenant
    data.
    """
    offerta = _validated_offer(payload)
    if isinstance(offerta, JSONResponse):
        return offerta
    normalized = offerta.model_dump(exclude={"cte_pdf", "cte_retry_token"})
    fixed_with_losses = None
    if offerta.tariffa == "Fisso" and offerta.tipo_fornitura == "Luce" and offerta.prezzo_kwh is not None:
        fixed_with_losses = offerta.prezzo_kwh * offerta.loss_coefficient
    return {"offerta": normalized, "economic_preview": {
        "fixed_price_with_losses": fixed_with_losses,
        "archive_eligible": True,
        "economically_verified": bool(offerta.economic_details) and
            offerta.economic_details.get("review_status") in {"verified", "normalized"},
        "comparison_eligible": bool(offerta.economic_details) and
            offerta.economic_details.get("review_status") in {"verified", "normalized"} and
            offerta.economic_details.get("dispatch", {}).get("mode") != "unknown",
    }}

@router.post("/salva-offerta", summary="Salva un'offerta CTE in PostgreSQL")
def salva(payload: dict, user: CurrentUser = Depends(current_user)):
    offerta = _validated_offer(payload)
    if isinstance(offerta, JSONResponse):
        return offerta

    return _salva_validata(offerta, user.tenant_id)


@router.post("/salva-offerta-manuale", summary="Salva una CTE corretta manualmente senza rieseguire l'AI")
def salva_manuale(payload: dict, user: CurrentUser = Depends(current_user)):
    offerta = _validated_offer(payload)
    if isinstance(offerta, JSONResponse):
        return offerta
    return _salva_validata(offerta, user.tenant_id)


def _salva_validata(offerta: OffertaInput, tenant_id: str):

    dati = offerta.model_dump(exclude={"cte_pdf", "cte_retry_token"})
    if offerta.cte_retry_token:
        raise HTTPException(status_code=422, detail="Retry CTE non supportato: ripeti il salvataggio del PDF originale")
    try:
        existing_offer_id = find_duplicate_cte_offer(dati, tenant_id=tenant_id)
    except ConfigurationError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        logger.exception("[CTE] PostgreSQL controllo duplicati fallito")
        raise HTTPException(status_code=500, detail="Controllo duplicati CTE fallito") from error
    if existing_offer_id:
        return JSONResponse(status_code=409, content={
            "detail": "CTE già presente", "existing_offer_id": existing_offer_id,
        })
    try:
        # Early rejection avoids the Bucket upload when no active CTE slot remains.
        ensure_active_cte_capacity(tenant_id, offerta.valid_until)
    except UsageLimitError as error:
        return JSONResponse(status_code=403, content=error.payload())
    pdf_metadata = None
    if offerta.cte_pdf:
        filename = offerta.cte_pdf.filename
        if not filename.lower().endswith(".pdf") or any(character in filename for character in "/\\\r\n"):
            raise HTTPException(status_code=422, detail="Nome PDF CTE non valido")
        try:
            pdf = base64.b64decode(offerta.cte_pdf.content_base64, validate=True)
        except (ValueError, binascii.Error):
            raise HTTPException(status_code=422, detail="PDF CTE Base64 non valido")
        if not pdf or b"%PDF-" not in pdf[:1024]:
            raise HTTPException(status_code=422, detail="L'allegato CTE deve essere un PDF originale valido")
        try:
            pdf_metadata = upload_cte_pdf(pdf, filename)
        except ConfigurationError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        except Exception as error:
            logger.exception("[CTE] Bucket upload fallito: %s", filename)
            raise HTTPException(status_code=502, detail="Caricamento PDF nel Bucket fallito") from error
    try:
        offer_id = insert_offer(dati, pdf_metadata, tenant_id=tenant_id)
    except UsageLimitError as error:
        if pdf_metadata:
            delete_pdf(pdf_metadata["object_key"])
        return JSONResponse(status_code=403, content=error.payload())
    except ConfigurationError as error:
        if pdf_metadata:
            delete_pdf(pdf_metadata["object_key"])
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        if pdf_metadata:
            try:
                delete_pdf(pdf_metadata["object_key"])
            except Exception:
                logger.exception("[CTE] Cleanup Bucket fallito dopo errore PostgreSQL")
        logger.exception("[CTE] PostgreSQL salvataggio fallito: %s", offerta.fonte_cte)
        raise HTTPException(status_code=500, detail="Salvataggio offerta PostgreSQL fallito") from error
    logger.info("[CTE] PostgreSQL salvato: %s - %s", offerta.fonte_cte, offer_id)
    return {"successo": True, "id": offer_id}

