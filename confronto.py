from database_service import get_offerte
from market_price_service import MarketPriceError, get_prezzo_mercato
from datetime import datetime
from decimal import Decimal
import math
import logging

logger = logging.getLogger("uvicorn.error")


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    return float(value) if math.isfinite(float(value)) else None

def confronta_offerte(bolletta, *, tenant_id=None):
    kwh_totali = bolletta["kwh_totali"]
    mesi_bolletta = bolletta["mesi_bolletta"]
    spesa_vendita_energia = bolletta["spesa_vendita_energia"]
    quota_fissa = bolletta["quota_fissa_vendita"]  # Commercial fixed cost in EUR/month.
    tipo_fornitura = bolletta["tipo_fornitura"]
    tipologia_cliente = bolletta["tipologia_cliente"]
    data = bolletta["data_riferimento"]
   
    
    kwh_mensili = kwh_totali / mesi_bolletta
    spesa_mensile = (spesa_vendita_energia / mesi_bolletta) + quota_fissa
    prezzo_effettivo = spesa_mensile / kwh_mensili

    customer_power_kw = bolletta.get("potenza_kw")
    if customer_power_kw is None:
        logger.warning("customer_power_kw missing - power eligibility filter skipped")
    offerte = get_offerte(tipo_fornitura, tipologia_cliente, customer_power_kw, tenant_id=tenant_id)
    candidati = []
    for offerta in offerte:
        fields = offerta.get("fields", {})
        tipo_tariffa = fields.get("Tipo tariffa")
        id_offerta = fields.get("id_offerta") or offerta.get("id")
        if tipo_tariffa == "Fisso":
            prezzo = _finite_number(fields.get("Prezzo fisso €/kWh"))
            if prezzo is None:
                logger.warning("[CONFRONTO] offerta esclusa id=%s motivo=prezzo_fisso_non_valido", id_offerta)
                continue
            candidati.append((offerta, prezzo))
        elif tipo_tariffa == "Variabile":
            spread = _finite_number(fields.get("Spread €/kWh"))
            if spread is None:
                logger.warning("[CONFRONTO] offerta esclusa id=%s motivo=spread_non_valido", id_offerta)
                continue
            candidati.append((offerta, spread))

    prezzo_mercato = None
    disp = None
    if any(offerta.get("fields", {}).get("Tipo tariffa") == "Variabile"
           for offerta, _ in candidati):
        try:
            dati_mercato = get_prezzo_mercato(tipo_fornitura, data)
            prezzo_mercato = dati_mercato["prezzo_medio"]
            disp = dati_mercato["disp"]
        except MarketPriceError as error:
            logger.warning("[CONFRONTO] offerte variabili escluse: prezzo di mercato non disponibile: %s", error)

    confronti = []

    for offerta, valore_economico in candidati:
        fields = offerta.get("fields", {})
        tipo_tariffa = fields.get("Tipo tariffa")
        costo_fisso = fields.get("Costo fisso mensile", 0)
        id_offerta = fields.get("id_offerta")

        if tipo_tariffa == "Fisso":
            prezzo_kwh = valore_economico
        elif prezzo_mercato is not None:
            prezzo_kwh = prezzo_mercato + valore_economico
        else:
            continue

        if tipo_tariffa == "Fisso":
            costo_stimato = prezzo_kwh * 1.10 * kwh_mensili + costo_fisso
        else:
            costo_stimato = (prezzo_kwh + disp) * kwh_mensili + costo_fisso
        delta = costo_stimato - spesa_mensile

        if delta < 0:
            tipo_diff = "Risparmio"
            percentuale = abs(delta) / spesa_mensile * 100
        else:
            tipo_diff = "Spesa in più"
            percentuale = delta / spesa_mensile * 100 if spesa_mensile else 0

        confronti.append({
            "id": id_offerta,
            "fornitore": fields.get("Fornitore"),  # visibile solo nel backend
            "nome_offerta": fields.get("Nome offerta"),
            "tariffa": tipo_tariffa,
            "prezzo_kwh": round(prezzo_kwh, 4),
            "costo_fisso": costo_fisso,
            "totale_simulato": round(costo_stimato, 2),
            "risparmio_annuo": round(-delta * 12, 2),
            "prezzo_effettivo_pagato": round(prezzo_effettivo, 4),
            "differenza_mensile": round(delta, 2),
            "tipo_differenza": tipo_diff,
            "percentuale": round(percentuale, 2),
            "notes": fields.get("Note"),
            "valid_from": fields.get("valid_from"),
            "valid_until": fields.get("valid_until"),
            # The URL is internal to this API; credentials and object keys never reach clients.
            "cte": ({"filename": fields.get("pdf_filename"), "url": f"https://backend-net-billy-production.up.railway.app/cte-offers/{offerta['id']}/pdf"}
                    if fields.get("has_pdf") else None)
        })

    confronti.sort(key=lambda x: x["totale_simulato"])
    return confronti
