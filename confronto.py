from datetime import date
from decimal import Decimal
import logging
import math
from psycopg import OperationalError

from database_service import get_offerte
import os

from economic_model import (EconomicDetails, compose_unit_price,
                            conventional_economic_policy,
                            is_legacy_details, monthly_comparison,
                            normalize_bill_for_comparison,
                            normalize_electricity_bill_conventional)
import market_price_service as market_service

MarketPriceError = market_service.MarketPriceError
get_prezzo_mercato = market_service.get_prezzo_mercato


def get_corrispettivo_centralizzato(supply_type, comparison_date):
    reader = getattr(market_service, "get_corrispettivo_centralizzato", None)
    if reader is None:  # compatibility for isolated legacy test modules
        payload = get_prezzo_mercato(supply_type, comparison_date)
        if payload.get("disp") is None:
            raise MarketPriceError("corrispettivo centralizzato non disponibile")
        return {"valore": payload["disp"], "data_riferimento": comparison_date}
    return reader(supply_type, comparison_date)

logger = logging.getLogger("uvicorn.error")


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    return value if math.isfinite(float(value)) else None


def _legacy_details(tariff_type: str) -> dict:
    return EconomicDetails.model_validate({
        "dispatch": {"mode": "regulated" if tariff_type == "Variabile" else "not_applicable"},
        "review_status": "legacy_unverified",
    }).model_dump(mode="json")


def _offer_economics(fields: dict, supply_type: str):
    tariff = fields.get("Tipo tariffa")
    raw_details = fields.get("Economic details")
    warnings = []
    if is_legacy_details(raw_details):
        details = _legacy_details(tariff)
        status = "legacy_unverified"
        warnings.append("Offerta legacy: dati economici non verificati")
        index_coefficient = 1
        loss_coefficient = Decimal("1.10") if supply_type == "Luce" else 1
        additional = 0
    else:
        try:
            parsed = EconomicDetails.model_validate(raw_details)
        except Exception as error:
            logger.warning("[CONFRONTO] economic_details non validi: %s", error)
            return None
        details = parsed.model_dump(mode="json")
        status = parsed.review_status
        if status in {"insufficient", "legacy_unverified"}:
            return None
        if parsed.loss_classification == "ambiguo" or parsed.dispatch.mode == "unknown":
            return None
        if tariff == "Variabile" and parsed.spread.status in {"proposed_zero", "unknown"}:
            return None
        if parsed.loss_classification == "netto_presunto":
            warnings.append("Perdite non specificate: prezzo considerato netto")
            status = "comparable_with_warning"
        index_coefficient = fields.get("Index coefficient")
        loss_coefficient = fields.get("Loss coefficient")
        additional = fields.get("Additional unit cost")
    if supply_type == "Gas":
        loss_coefficient = 1
    return ({"details": details, "index_coefficient": index_coefficient,
             "loss_coefficient": loss_coefficient, "additional": additional}, status, warnings)


def confronta_offerte(bolletta, *, tenant_id=None):
    consumption = bolletta["kwh_totali"]
    months = bolletta["mesi_bolletta"]
    current_variable_period = bolletta["spesa_vendita_energia"]
    current_fixed_cost = bolletta["quota_fissa_vendita"]
    supply_type = bolletta["tipo_fornitura"]
    customer_type = bolletta["tipologia_cliente"]
    comparison_date = bolletta["data_riferimento"]
    candidate_mode = os.getenv("NET_BILLY_CTE_EXTRACTION_PROFILE", "legacy").strip().casefold() in {
        "candidate", "candidate_v2", "v2"
    }
    scope = bolletta.get("economic_scope")
    included = scope.get("sales_includes") if isinstance(scope, dict) else None
    verified_scope = (
        isinstance(included, dict) and scope.get("status") == "verified"
        and all(isinstance(included.get(key), bool)
                for key in ("imbalance", "dispatch", "capacity", "additional"))
    )
    mixed_sales_total = isinstance(scope, dict) and scope.get("sales_includes_fixed") is True
    if (candidate_mode and supply_type == "Luce" and verified_scope
            and scope.get("sales_includes_fixed", True) and consumption > 0):
        # Preserve the existing ranking for callers with an explicitly mixed sales total.
        current_variable_period = normalize_bill_for_comparison(
            bill=bolletta)["comparable_sales_excluding_fixed_eur"]

    customer_power_kw = bolletta.get("potenza_kw")
    power_warning = customer_power_kw is None
    if power_warning:
        logger.warning("customer_power_kw missing - power eligibility filter skipped")
    offers = get_offerte(supply_type, customer_type, customer_power_kw, tenant_id=tenant_id)
    market = market_error = centralized = centralized_reference = centralized_error = None
    comparisons = []

    for offer in offers:
        fields = offer.get("fields", {})
        tariff = fields.get("Tipo tariffa")
        offer_id = fields.get("id_offerta") or offer.get("id")
        fixed_price = _finite_number(fields.get("Prezzo fisso €/kWh"))
        spread = _finite_number(fields.get("Spread €/kWh"))
        if tariff == "Fisso" and fixed_price is None:
            logger.warning("[CONFRONTO] offerta esclusa id=%s motivo=prezzo_fisso_non_valido", offer_id)
            continue
        if tariff == "Variabile" and spread is None:
            logger.warning("[CONFRONTO] offerta esclusa id=%s motivo=spread_non_valido", offer_id)
            continue
        economics = _offer_economics(fields, supply_type)
        if economics is None:
            logger.warning("[CONFRONTO] offerta esclusa id=%s motivo=dati_economici_non_confrontabili", offer_id)
            continue
        parameters, economic_status, warnings = economics
        details = EconomicDetails.model_validate(parameters["details"])

        if (candidate_mode and details.extraction_profile == "candidate_v2" and
                supply_type == "Luce" and not verified_scope):
            logger.warning("[CONFRONTO] offerta candidata esclusa: perimetro bolletta da verificare")
            continue

        if tariff == "Variabile" and market is None and market_error is None:
            try:
                market_payload = get_prezzo_mercato(supply_type, comparison_date)
                market = market_payload["prezzo_medio"]
                # Compatibility with recorded/mocked legacy responses. The real
                # service no longer couples the charge to the market index.
                if economic_status == "legacy_unverified" and "disp" in market_payload:
                    centralized = market_payload["disp"]
            except MarketPriceError as error:
                market_error = error
                logger.warning("[CONFRONTO] offerte variabili escluse: prezzo di mercato non disponibile: %s", error)
        if tariff == "Variabile" and market is None:
            continue
        if details.dispatch.mode == "regulated" and centralized is None and centralized_error is None:
            if details.extraction_profile == "candidate_v2" and supply_type == "Luce":
                # The candidate path uses the approved deterministic convention;
                # documentary regulated values remain diagnostic only.
                centralized = float(conventional_economic_policy().total_eur_kwh)
                centralized_reference = "approved_conventional_policy"
            else:
                try:
                    charge = get_corrispettivo_centralizzato(supply_type, comparison_date)
                    centralized = charge["valore"]
                    reference = charge["data_riferimento"]
                    centralized_reference = reference.isoformat() if isinstance(reference, date) else str(reference)
                except MarketPriceError as error:
                    centralized_error = error
                    logger.warning("[CONFRONTO] offerte escluse id=%s motivo=corrispettivo_non_disponibile", offer_id)
        if details.dispatch.mode == "regulated" and centralized is None:
            continue

        try:
            unit_price = compose_unit_price(
                supply_type=supply_type, tariff_type=tariff, fixed_price=fixed_price,
                spread=spread, market_price=market,
                index_coefficient=parameters["index_coefficient"],
                loss_coefficient=parameters["loss_coefficient"],
                additional_unit_cost=parameters["additional"],
                economic_details=details, centralized_charge=centralized)
            result = monthly_comparison(
                unit_price=unit_price, consumption=consumption, months=months,
                offer_fixed_cost=fields.get("Costo fisso mensile", 0),
                current_variable_period=current_variable_period,
                current_fixed_cost=current_fixed_cost)
        except (ValueError, TypeError) as error:
            logger.warning("[CONFRONTO] offerta esclusa id=%s motivo=%s", offer_id, error)
            continue

        delta = result["offer_cost"] - result["current_cost"]
        percentage = abs(delta) / result["current_cost"] * 100 if result["current_cost"] else Decimal("0")
        if power_warning and (fields.get("min_power_kw") is not None or fields.get("max_power_kw") is not None):
            warnings.append("Applicabilità dei limiti di potenza non verificata")
        comparisons.append({
            "id": offer_id, "fornitore": fields.get("Fornitore"),
            "nome_offerta": fields.get("Nome offerta"), "tariffa": tariff,
            "prezzo_kwh": round(float(unit_price), 4),
            "unita_prezzo": "EUR/Smc" if supply_type == "Gas" else "EUR/kWh",
            "costo_fisso": fields.get("Costo fisso mensile", 0),
            "totale_simulato": round(float(result["offer_cost"]), 2),
            "totale_periodo_simulato": round(float(result["offer_cost"] * Decimal(str(months))), 2),
            "risparmio_annuo": round(float(result["annual_saving"]), 2),
            "risparmio_periodo": round(float(-delta * Decimal(str(months))), 2),
            "prezzo_effettivo_pagato": (None if result["effective_unit_price"] is None else round(float(result["effective_unit_price"]), 4)),
            "differenza_mensile": round(float(delta), 2),
            "tipo_differenza": "Risparmio" if delta < 0 else "Spesa in più",
            "percentuale": round(float(percentage), 2),
            "economic_status": economic_status, "economic_warnings": warnings,
            "bill_normalization_status": "not_applicable",
            "bill_commercial_net_price": None,
            "centralized_charge_reference_date": centralized_reference if details.dispatch.mode == "regulated" else None,
            "notes": fields.get("Note"), "valid_from": fields.get("valid_from"),
            "valid_until": fields.get("valid_until"),
            "cte": ({"filename": fields.get("pdf_filename"), "url": f"https://backend-net-billy-production.up.railway.app/cte-offers/{offer['id']}/pdf"} if fields.get("has_pdf") else None),
        })
    if supply_type == "Luce" and comparisons:
        bill_normalization_status = "conventional_unavailable"
        bill_commercial_net_price = None
        if consumption > 0 and market_error is None and not mixed_sales_total:
            try:
                pun = market if market is not None else get_prezzo_mercato(
                    supply_type, comparison_date)["prezzo_medio"]
                if _finite_number(pun) is not None:
                    policy = conventional_economic_policy()
                    losses = policy.low_voltage_loss_coefficient
                    normalized = normalize_electricity_bill_conventional(
                        consumption_kwh=consumption,
                        sales_variable_eur=bolletta["spesa_vendita_energia"],
                        fixed_sales_eur=0,
                        imbalance_unit_eur_kwh=Decimal(str(pun)) * Decimal("0.01") * losses,
                        additional_unit_cost_eur_kwh=0,
                        loss_coefficient=losses,
                        policy=policy,
                    )
                    bill_normalization_status = normalized["status"]
                    bill_commercial_net_price = round(float(normalized["commercial_net_eur_kwh"]), 8)
            except (RuntimeError, OperationalError, ValueError) as error:
                logger.warning("[CONFRONTO] stima convenzionale bolletta non disponibile: %s", error)
        for comparison in comparisons:
            comparison["bill_normalization_status"] = bill_normalization_status
            comparison["bill_commercial_net_price"] = bill_commercial_net_price

    comparisons.sort(key=lambda item: item["totale_simulato"])
    return comparisons
