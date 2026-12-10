"""Deterministic CTE economic normalization and unit-price composition."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


LossClassification = Literal[
    "netto_esplicito", "lordo_esplicito", "netto_dedotto",
    "lordo_dedotto", "netto_presunto", "ambiguo",
]
DispatchMode = Literal["included", "explicit", "regulated", "not_applicable", "unknown"]
ReviewStatus = Literal["verified", "normalized", "legacy_unverified", "insufficient"]


CONVENTIONAL_POLICY_ID = "NB-CONVENTIONAL-ELECTRICITY-2026-12-08"
# Definitive NET BILLY convention for low-voltage electricity (BT).
# This is intentionally hardcoded: it is not user-, environment-, database-,
# or provider-configurable.
LOW_VOLTAGE_LOSS_COEFFICIENT = Decimal("1.10")


class ConventionalEconomicPolicy(BaseModel):
    """Versioned, non-contractual parameters for the isolated comparison path."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    policy_id: str = CONVENTIONAL_POLICY_ID
    scope: Literal["electricity_kwh_withdrawn"] = "electricity_kwh_withdrawn"
    dispatch_eur_kwh: Decimal = Decimal("0.007")
    capacity_market_eur_kwh: Decimal = Decimal("0.005")
    source: Literal["project_responsible_approved_convention"] = "project_responsible_approved_convention"
    operational: bool = False

    @model_validator(mode="after")
    def validate_values(self):
        if self.dispatch_eur_kwh < 0 or self.capacity_market_eur_kwh < 0:
            raise ValueError("i corrispettivi convenzionali non possono essere negativi")
        return self

    @property
    def low_voltage_loss_coefficient(self) -> Decimal:
        """Return the definitive BT convention, never a configurable field."""
        return LOW_VOLTAGE_LOSS_COEFFICIENT

    @property
    def total_eur_kwh(self) -> Decimal:
        return self.dispatch_eur_kwh + self.capacity_market_eur_kwh


def conventional_economic_policy() -> ConventionalEconomicPolicy:
    """Return the immutable default policy; it is deliberately not operational."""
    return ConventionalEconomicPolicy()


def normalize_electricity_bill_conventional(*, consumption_kwh, sales_variable_eur,
                                            fixed_sales_eur, imbalance_unit_eur_kwh,
                                            additional_unit_cost_eur_kwh,
                                            loss_coefficient=1,
                                            dispatch_included=True,
                                            capacity_included=True,
                                            imbalance_included=True,
                                            additional_included=True,
                                            policy: ConventionalEconomicPolicy | None = None) -> dict:
    """Estimate commercial net price from an aggregated electricity sales amount.

    Components are subtracted only when the caller explicitly states they are
    included in the aggregated amount. Missing required values remain errors;
    no missing economic information is converted to zero.
    """
    policy = policy or conventional_economic_policy()
    quantity = decimal_value(consumption_kwh, field="consumi kWh")
    sales = decimal_value(sales_variable_eur, field="spesa vendita")
    fixed = decimal_value(fixed_sales_eur, field="quote fisse vendita")
    loss = decimal_value(loss_coefficient, field="coefficiente perdite")
    if quantity <= 0:
        raise ValueError("consumi kWh devono essere positivi")
    if loss <= 0:
        raise ValueError("coefficiente perdite non positivo")

    subtracted: dict[str, Decimal] = {}
    if imbalance_included:
        subtracted["imbalance"] = decimal_value(imbalance_unit_eur_kwh, field="sbilanciamento")
    if dispatch_included:
        subtracted["dispatch"] = policy.dispatch_eur_kwh
    if capacity_included:
        subtracted["capacity_market"] = policy.capacity_market_eur_kwh
    if additional_included:
        subtracted["additional"] = decimal_value(additional_unit_cost_eur_kwh, field="altri costi unitari")

    aggregated_unit = (sales - fixed) / quantity
    commercial_gross = aggregated_unit - sum(subtracted.values(), Decimal("0"))
    commercial_net = commercial_gross / loss
    if commercial_net < 0:
        raise ValueError("prezzo commerciale netto negativo")
    return {
        "policy_id": policy.policy_id,
        "status": "conventional_calculable",
        "consumption_kwh": quantity,
        "sales_variable_eur": sales,
        "fixed_sales_eur": fixed,
        "commercial_gross_eur_kwh": commercial_gross,
        "commercial_net_eur_kwh": commercial_net,
        "loss_coefficient": loss,
        "subtracted_components_eur_kwh": subtracted,
        "conventional_dispatch_eur_kwh": policy.dispatch_eur_kwh if dispatch_included else Decimal("0"),
        "conventional_capacity_eur_kwh": policy.capacity_market_eur_kwh if capacity_included else Decimal("0"),
    }


def normalize_bill_for_comparison(*, bill: dict,
                                  policy: ConventionalEconomicPolicy | None = None) -> dict:
    """Normalize a bill only when its sales-component perimeter is explicit.

    ``economic_scope`` is an application-side verification record, not provider
    data.  Missing or indeterminate scope is deliberately returned as manual
    review rather than silently assuming that regulated components are present.
    """
    if bill.get("tipo_fornitura") != "Luce":
        return {"status": "not_applicable", "reason": "gas_methodology"}
    scope = bill.get("economic_scope")
    if not isinstance(scope, dict) or scope.get("status") != "verified":
        return {"status": "manual_review", "reason": "bill_sales_perimeter_unknown"}
    included = scope.get("sales_includes")
    if not isinstance(included, dict):
        return {"status": "manual_review", "reason": "bill_component_scope_unknown"}
    required = ("imbalance", "dispatch", "capacity", "additional")
    if any(key not in included or not isinstance(included[key], bool) for key in required):
        return {"status": "manual_review", "reason": "bill_component_scope_incomplete"}

    policy = policy or conventional_economic_policy()
    imbalance = decimal_value(scope.get("imbalance_unit_eur_kwh", 0), field="sbilanciamento")
    additional = decimal_value(scope.get("additional_unit_cost_eur_kwh", 0), field="altri costi unitari")
    fixed_sales_period = decimal_value(bill["quota_fissa_vendita"], field="quota fissa") * decimal_value(bill["mesi_bolletta"], field="mesi bolletta")
    sales_includes_fixed = scope.get("sales_includes_fixed", True)
    fixed_sales_for_model = fixed_sales_period if sales_includes_fixed else Decimal("0")
    normalized = normalize_electricity_bill_conventional(
        consumption_kwh=bill["kwh_totali"],
        sales_variable_eur=bill["spesa_vendita_energia"],
        # The bill extraction contract stores the fixed sales amount per
        # month; the economic normalizer receives the billed-period amount.
        fixed_sales_eur=fixed_sales_for_model,
        imbalance_unit_eur_kwh=imbalance,
        additional_unit_cost_eur_kwh=additional,
        loss_coefficient=policy.low_voltage_loss_coefficient,
        dispatch_included=included["dispatch"],
        capacity_included=included["capacity"],
        imbalance_included=included["imbalance"],
        additional_included=included["additional"],
        policy=policy,
    )
    excluded = Decimal("0")
    components = {
        "imbalance": imbalance,
        "dispatch": policy.dispatch_eur_kwh,
        "capacity": policy.capacity_market_eur_kwh,
        "additional": additional,
    }
    for name, value in components.items():
        if not included[name]:
            excluded += value
    quantity = normalized["consumption_kwh"]
    comparable_sales = normalized["sales_variable_eur"] + quantity * excluded
    if not sales_includes_fixed:
        # The extracted sales amount is already variable-only.  Keep the
        # separate fixed fee out of the variable period amount so
        # ``monthly_comparison`` adds it exactly once.
        comparable_sales = normalized["sales_variable_eur"]
    comparable_variable = (
        comparable_sales if not sales_includes_fixed else
        comparable_sales - normalized["fixed_sales_eur"]
    )
    return {
        **normalized,
        "status": "verified",
        "bill_fixed_sales_period_eur": fixed_sales_period,
        "comparable_sales_variable_eur": comparable_sales,
        "comparable_sales_excluding_fixed_eur": comparable_variable,
        "comparable_current_cost_eur": comparable_sales + (fixed_sales_period if not sales_includes_fixed else Decimal("0")),
        "commercial_gross_inferred_eur_kwh": normalized["commercial_net_eur_kwh"] * policy.low_voltage_loss_coefficient,
    }


def conventional_cte_unit_price(*, commercial_gross_eur_kwh,
                                imbalance_unit_eur_kwh=Decimal("0"),
                                loss_coefficient=LOW_VOLTAGE_LOSS_COEFFICIENT,
                                documentary_dispatch_eur_kwh=None,
                                documentary_capacity_eur_kwh=None,
                                dispatch_already_included=False,
                                capacity_already_included=False,
                                policy: ConventionalEconomicPolicy | None = None) -> dict:
    """Reconstruct an electricity CTE price without touching ranking output."""
    policy = policy or conventional_economic_policy()
    gross = decimal_value(commercial_gross_eur_kwh, field="prezzo commerciale lordo")
    imbalance = decimal_value(imbalance_unit_eur_kwh, field="sbilanciamento")
    loss = decimal_value(loss_coefficient, field="coefficiente perdite")
    if gross < 0 or imbalance < 0 or loss <= 0:
        raise ValueError("componenti CTE non valide")

    if dispatch_already_included:
        dispatch = Decimal("0")
        dispatch_source = "already_included"
    elif documentary_dispatch_eur_kwh is not None:
        dispatch = decimal_value(documentary_dispatch_eur_kwh, field="dispacciamento documentale")
        dispatch_source = "documentary"
    else:
        dispatch = policy.dispatch_eur_kwh
        dispatch_source = "conventional"

    if capacity_already_included:
        capacity = Decimal("0")
        capacity_source = "already_included"
    elif documentary_capacity_eur_kwh is not None:
        capacity = decimal_value(documentary_capacity_eur_kwh, field="capacita documentale")
        capacity_source = "documentary"
    else:
        capacity = policy.capacity_market_eur_kwh
        capacity_source = "conventional"

    return {
        "policy_id": policy.policy_id,
        "status": "conventional_calculable",
        "commercial_gross_eur_kwh": gross,
        "commercial_net_eur_kwh": gross / loss,
        "loss_coefficient": loss,
        "imbalance_eur_kwh": imbalance,
        "dispatch_eur_kwh": dispatch,
        "dispatch_source": dispatch_source,
        "capacity_market_eur_kwh": capacity,
        "capacity_source": capacity_source,
        "unit_price_conventional_eur_kwh": gross + imbalance + dispatch + capacity,
    }


def conventional_sales_spend(*, consumption_kwh, unit_price_conventional_eur_kwh,
                             fixed_fee_eur, months=1) -> Decimal:
    """Calculate comparable sales spend; taxes and non-sales items are excluded."""
    quantity = decimal_value(consumption_kwh, field="consumi kWh")
    unit_price = decimal_value(unit_price_conventional_eur_kwh, field="prezzo convenzionale")
    fixed = decimal_value(fixed_fee_eur, field="quota fissa")
    period = decimal_value(months, field="periodo mesi")
    if quantity < 0 or period <= 0 or unit_price < 0 or fixed < 0:
        raise ValueError("input spesa convenzionale non valido")
    return quantity * unit_price + fixed


def decimal_value(value, *, field: str, allow_none: bool = False) -> Decimal | None:
    if value is None or value == "":
        if allow_none:
            return None
        raise ValueError(f"{field} mancante")
    try:
        result = Decimal(str(value).replace(",", "."))
    except (InvalidOperation, ValueError, TypeError) as error:
        raise ValueError(f"{field} non numerico") from error
    if not result.is_finite():
        raise ValueError(f"{field} non finito")
    return result


class OriginalPrice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str | None = None
    unit: str | None = None
    label: str | None = None
    scope: Literal["energy_only", "all_in", "unknown"] = "unknown"


class SpreadDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pure: str | None = None
    coefficient: str = "1"
    normalized: str | None = None
    unit: str | None = None
    status: Literal["documented", "explicit_zero", "proposed_zero", "confirmed_zero", "unknown"] = "unknown"


class DispatchDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: DispatchMode = "unknown"
    value: str | None = None
    unit: str | None = None
    regulatory_reference: str | None = None

    @model_validator(mode="after")
    def explicit_requires_value(self):
        if self.mode == "explicit":
            decimal_value(self.value, field="dispatch.value")
        elif self.value is not None and self.mode != "included":
            decimal_value(self.value, field="dispatch.value")
        return self


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: int | None = Field(default=None, ge=1)
    text: str | None = None


class EconomicDetails(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    original_price: OriginalPrice = Field(default_factory=OriginalPrice)
    loss_classification: LossClassification | None = None
    spread: SpreadDetails = Field(default_factory=SpreadDetails)
    dispatch: DispatchDetails = Field(default_factory=DispatchDetails)
    reference_index: str | None = None
    documentary_formula: str | None = None
    documentary_components: list[dict] = Field(default_factory=list)
    evidence: Evidence = Field(default_factory=Evidence)
    review_status: ReviewStatus = "insufficient"
    warning: str | None = None
    extraction_profile: Literal["legacy", "candidate_v2"] | None = None


def legacy_economic_details() -> dict:
    """An empty JSONB is the canonical, unambiguous legacy marker."""
    return {}


def is_legacy_details(value) -> bool:
    return value in (None, {}, "")


def classify_fixed_electricity(*, indication: str | None, label: str | None,
                               scope: str | None) -> LossClassification:
    text = " ".join(part for part in (indication, label) if part).casefold()
    explicit_net = any(token in text for token in ("netto perdite", "perdite escluse", "al netto delle perdite"))
    explicit_gross = any(token in text for token in ("lordo perdite", "perdite incluse", "comprensivo delle perdite"))
    if explicit_net and explicit_gross:
        return "ambiguo"
    if explicit_net:
        return "netto_esplicito"
    if explicit_gross:
        return "lordo_esplicito"
    normalized_label = (label or "").casefold().replace(" ", "")
    if "pnetto" in normalized_label:
        return "netto_dedotto"
    if "plordo" in normalized_label:
        return "lordo_dedotto"
    return "netto_presunto" if scope == "energy_only" else "ambiguo"


def normalize_fixed_price(original, classification: LossClassification,
                          loss_coefficient) -> Decimal:
    price = decimal_value(original, field="prezzo originale")
    coefficient = decimal_value(loss_coefficient, field="coefficiente perdite")
    if coefficient <= 0:
        raise ValueError("coefficiente perdite non positivo")
    if classification in ("lordo_esplicito", "lordo_dedotto"):
        return price / coefficient
    if classification == "ambiguo":
        raise ValueError("prezzo fisso ambiguo: verifica operatore necessaria")
    return price


def normalize_spread(pure, coefficient="1", aggregate=None) -> Decimal:
    if aggregate not in (None, ""):
        return decimal_value(aggregate, field="maggiorazione complessiva")
    return decimal_value(pure, field="spread puro") * decimal_value(coefficient, field="coefficiente spread")


def resolve_dispatch(details: EconomicDetails | dict, centralized_charge=None) -> Decimal:
    details = details if isinstance(details, EconomicDetails) else EconomicDetails.model_validate(details)
    dispatch = details.dispatch
    if dispatch.mode in ("included", "not_applicable"):
        return Decimal("0")
    if dispatch.mode == "explicit":
        return decimal_value(dispatch.value, field="dispatch.value")
    if dispatch.mode == "regulated":
        return decimal_value(centralized_charge, field="corrispettivo centralizzato")
    raise ValueError("dispacciamento/CCR non determinabile: verifica operatore necessaria")


def compose_unit_price(*, supply_type: str, tariff_type: str,
                       fixed_price=None, spread=None, market_price=None,
                       index_coefficient=1, loss_coefficient=1,
                       additional_unit_cost=0, economic_details: EconomicDetails | dict,
                       centralized_charge=None) -> Decimal:
    details = economic_details if isinstance(economic_details, EconomicDetails) else EconomicDetails.model_validate(economic_details)
    if tariff_type == "Fisso":
        base = decimal_value(fixed_price, field="prezzo fisso")
        if supply_type == "Luce":
            base *= decimal_value(loss_coefficient, field="coefficiente perdite")
    elif tariff_type == "Variabile":
        base = (decimal_value(market_price, field="indice mercato") *
                decimal_value(index_coefficient, field="coefficiente indice") +
                decimal_value(spread, field="spread normalizzato"))
    else:
        raise ValueError("tipo tariffa non supportato")
    return (base + decimal_value(additional_unit_cost, field="altri costi unitari") +
            resolve_dispatch(details, centralized_charge))


def monthly_comparison(*, unit_price, consumption, months, offer_fixed_cost,
                       current_variable_period, current_fixed_cost) -> dict:
    month_count = decimal_value(months, field="mesi bolletta")
    if month_count <= 0:
        raise ValueError("mesi bolletta deve essere positivo")
    monthly_consumption = decimal_value(consumption, field="consumo") / month_count
    offer_cost = decimal_value(unit_price, field="prezzo unitario") * monthly_consumption + decimal_value(offer_fixed_cost, field="quota fissa offerta")
    current_cost = decimal_value(current_variable_period, field="spesa vendita") / month_count + decimal_value(current_fixed_cost, field="quota fissa attuale")
    effective = None if monthly_consumption == 0 else current_cost / monthly_consumption
    return {"monthly_consumption": monthly_consumption, "offer_cost": offer_cost,
            "current_cost": current_cost, "effective_unit_price": effective,
            "annual_saving": (current_cost - offer_cost) * Decimal("12")}


def normalize_structured_payload(payload: dict) -> dict:
    """Recompute normalized legacy fields from versioned documentary details."""
    result = dict(payload)
    raw_details = result.get("economic_details")
    if is_legacy_details(raw_details):
        result.setdefault("index_coefficient", 1)
        result.setdefault("loss_coefficient", 1)
        result.setdefault("additional_unit_cost", 0)
        result["economic_details"] = legacy_economic_details()
        return result
    details = EconomicDetails.model_validate(raw_details)
    supply, tariff = result.get("tipo_fornitura"), result.get("tariffa")
    expected_unit = "kwh" if supply == "Luce" else "smc"
    for field, unit in (("prezzo originale", details.original_price.unit),
                        ("spread", details.spread.unit),
                        ("dispacciamento/CCR", details.dispatch.unit if details.dispatch.mode == "explicit" else None)):
        if unit and expected_unit not in unit.casefold().replace(" ", ""):
            raise ValueError(f"Unità {field} incoerente con {supply}")
    if tariff == "Variabile" and details.reference_index:
        index = details.reference_index.casefold()
        if (supply == "Luce" and "pun" not in index) or (supply == "Gas" and "psv" not in index):
            raise ValueError("Indice di mercato incoerente con la commodity")
    loss_coefficient = decimal_value(result.get("loss_coefficient", 1), field="coefficiente perdite")
    if supply == "Gas":
        loss_coefficient = Decimal("1")
    if tariff == "Fisso" and details.original_price.value is not None:
        if supply == "Luce":
            classification = details.loss_classification or "ambiguo"
            result["prezzo_kwh"] = float(normalize_fixed_price(
                details.original_price.value, classification, loss_coefficient))
        else:
            result["prezzo_kwh"] = float(decimal_value(details.original_price.value, field="prezzo originale"))
    if tariff == "Variabile" and details.spread.normalized is not None:
        result["spread"] = float(decimal_value(details.spread.normalized, field="spread normalizzato"))
    result["index_coefficient"] = float(decimal_value(result.get("index_coefficient", 1), field="coefficiente indice"))
    result["loss_coefficient"] = float(loss_coefficient)
    result["additional_unit_cost"] = float(decimal_value(result.get("additional_unit_cost", 0), field="altri costi unitari"))
    result["economic_details"] = details.model_dump(mode="json")
    return result
