"""Dedicated ScaleDown entity extraction and normalization for CTE PDFs."""
import logging
import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from cte_notes import format_cte_notes
from cte_validity import normalize_cte_validity
from economic_model import (EconomicDetails, LOW_VOLTAGE_LOSS_COEFFICIENT,
                            classify_fixed_electricity, normalize_fixed_price,
                            normalize_spread)
from scaledown_provider import ScaleDownResponseError, extract_pdf

logger = logging.getLogger("uvicorn.error")
_UNSET = object()

CTE_ENTITIES = {
    "tipo_fornitura": "Identifica l'oggetto dell'offerta: Luce oppure Gas. Usa il prodotto offerto, POD/kWh/PUN per Luce e PDR/Smc/PSV per Gas; ignora riferimenti normativi non pertinenti. Se ambiguo non inventare.",
    "tipologia_cliente": "Identifica il cliente ammesso: Residenziale oppure Business. Domestico equivale a Residenziale; non domestico, impresa, professionista, condominio o microimpresa equivalgono a Business. Non usare la partita IVA del fornitore.",
    "tariffa": "Identifica Fisso oppure Variabile per il periodo iniziale. PUN, PUN Index GME e PSV sono Variabile anche con spread zero. Non usare le condizioni di rinnovo; se mista o ambigua non inventare.",
    "fornitore": "Società che vende energia al cliente, non distributore o gestore di rete.",
    "nome_offerta": "Denominazione commerciale esatta dell'offerta.",
    "prezzo_energia_iniziale": "Prezzo unitario originale iniziale della componente indicata nel documento. Per un'offerta Luce a prezzo fisso, scegli il prezzo commerciale unitario esplicitamente al netto delle perdite di rete, anche quando il documento riporta anche il corrispondente lordo. Se è disponibile solo il lordo, restituisci il lordo come scritto. Se le perdite non sono specificate, restituisci il prezzo come scritto. Non normalizzare e non fare calcoli. Escludi rinnovi, trasporto, oneri, IVA e imposte.",
    "unita_prezzo_energia": "Unità originale associata al prezzo energia iniziale selezionato, per esempio €/kWh o €/Smc.",
    "denominazione_prezzo": "Denominazione documentale della componente del prezzo selezionato, per esempio Pnetto, Plordo, Pvol, Prezzo Luce o componente energia. Per Luce a prezzo fisso, riporta solo l'etichetta associata al valore restituito in prezzo_energia_iniziale, senza usare l'etichetta dell'altro prezzo o del rinnovo.",
    "prezzo_perimetro": "Indica se il prezzo è della sola energia oppure sintetico/all-in. Restituisci Sola energia, All-in o Non determinabile.",
    "perdite_indicazione": "Testo documentale che indica se le perdite di rete sono incluse, escluse, nette, lorde o contraddittorie. Per Luce a prezzo fisso, riferisciti esclusivamente al prezzo selezionato in prezzo_energia_iniziale: usa Perdite escluse se il documento lo indica esplicitamente come netto e Perdite incluse se lo indica esplicitamente come lordo. Se il documento dà indicazioni incompatibili per lo stesso prezzo, usa Perdite incluse e perdite escluse. Una coppia di prezzi netto e lordo chiaramente distinti non è una contraddizione. Se l'inclusione non è specificata per il prezzo selezionato, ometti il campo. Non dedurre e non calcolare.",
    "coefficiente_perdite": "Coefficiente numerico documentale delle perdite, solo se esplicito o univocamente indicato. Non calcolare.",
    "livello_tensione": "Livello di tensione esplicitamente applicabile all'offerta, per esempio bassa tensione (BT). Ometti se non indicato.",
    "prezzo_energia_rinnovo": "Prezzo previsto esclusivamente dopo il periodo iniziale; non confonderlo con il prezzo iniziale.",
    "spread": "Maggiorazione unitaria iniziale applicata a PUN o PSV. Non usare spread di rinnovo e non confondere con altri corrispettivi.",
    "unita_spread": "Unità originale dello spread iniziale.",
    "coefficiente_spread": "Coefficiente esplicitamente applicato allo spread. Ometti se non indicato.",
    "maggiorazione_complessiva": "Maggiorazione costante complessiva della formula variabile, se esplicitamente indicata e diversa dal solo spread puro.",
    "unita_maggiorazione_complessiva": "Unità della maggiorazione complessiva.",
    "indice_mercato": "Indice di mercato documentale, per esempio PUN, PUN Index GME, PSV o PSVDA.",
    "coefficiente_indice": "Coefficiente moltiplicativo esplicitamente applicato all'indice di mercato.",
    "altri_corrispettivi_unitari_totale": "Somma unitaria esplicitamente indicata degli altri corrispettivi di vendita non già compresi nel prezzo o nella maggiorazione. Non sommare valori autonomamente.",
    "unita_altri_corrispettivi": "Unità degli altri corrispettivi unitari.",
    "formula_documentale": "Formula economica così come scritta nel documento, senza interpretarla o eseguirla.",
    "evidenza_economica": "Breve citazione o riferimento di pagina/sezione che giustifica prezzo, perdite e formula.",
    "quota_commercializzazione": "Corrispettivo fisso commerciale di vendita CCV, PCV o equivalente. Escludi quote regolate, rete e oneri. Restituisci l'importo senza conversioni.",
    "periodicita_quota_commercializzazione": "Periodicità esplicita della quota commerciale: Mensile oppure Annuale. Se assente ometti il campo.",
    "valid_from": "Data esplicita di inizio della validità commerciale, non data documento o decorrenza cliente.",
    "valid_until": "Ultima data esplicita di adesione all'offerta, non durata contratto o scadenza del prezzo.",
    "vincoli": "Condizioni obbligatorie per aderire all'offerta.",
    "recesso_anticipato": "Penali, costi, recupero sconti e condizioni esplicite di recesso anticipato.",
    "fatturazione": "Periodicità esplicita di emissione delle fatture, per esempio Mensile o Bimestrale.",
    "min_power_kw": "Potenza minima ammessa dall'offerta in kW, solo se esplicita.",
    "max_power_kw": "Potenza massima ammessa dall'offerta in kW, solo se esplicita.",
    "condizioni_particolari": "Sconti, domiciliazione, bolletta digitale, limiti e altre condizioni rilevanti non già estratte.",
    "dispacciamento_importo": "Corrispettivo di dispacciamento esplicitamente quantificato; non estrarre un semplice riferimento normativo.",
    "dispacciamento_unita": "Unità originale del corrispettivo di dispacciamento quantificato.",
    "dispacciamento_riferimento_arera": "Riferimento ARERA sul dispacciamento quando non è indicato un importo numerico.",
    "dispacciamento_stato": "Indica: Incluso, Separato con importo, Separato regolatorio, Non applicabile o Non determinabile.",
}


class CTERawExtraction(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tipo_fornitura: Literal["Luce", "Gas", "Non determinabile"] = "Non determinabile"
    tipologia_cliente: Literal["Residenziale", "Business", "Non determinabile"] = "Non determinabile"
    tariffa: Literal["Fisso", "Variabile", "Non determinabile"] = "Non determinabile"
    fornitore: str | None = None
    nome_offerta: str | None = None
    prezzo_energia_iniziale: str | None = None
    unita_prezzo_energia: str | None = None
    denominazione_prezzo: str | None = None
    prezzo_perimetro: str | None = None
    perdite_indicazione: str | None = None
    coefficiente_perdite: str | None = None
    livello_tensione: str | None = None
    prezzo_energia_rinnovo: str | None = None
    spread: str | None = None
    unita_spread: str | None = None
    coefficiente_spread: str | None = None
    maggiorazione_complessiva: str | None = None
    unita_maggiorazione_complessiva: str | None = None
    indice_mercato: str | None = None
    coefficiente_indice: str | None = None
    altri_corrispettivi_unitari_totale: str | None = None
    unita_altri_corrispettivi: str | None = None
    formula_documentale: str | None = None
    evidenza_economica: str | None = None
    quota_commercializzazione: str | None = None
    periodicita_quota_commercializzazione: Literal["Mensile", "Annuale"] | None = None
    valid_from: str | None = None
    valid_until: str | None = None
    vincoli: str | None = None
    recesso_anticipato: str | None = None
    fatturazione: Literal["Mensile", "Bimestrale", "Non indicata"] = "Non indicata"
    min_power_kw: str | None = None
    max_power_kw: str | None = None
    condizioni_particolari: str | None = None
    dispacciamento_importo: str | None = None
    dispacciamento_unita: str | None = None
    dispacciamento_riferimento_arera: str | None = None
    dispacciamento_stato: str | None = None


_ALIASES = {
    "tipo_fornitura": {"luce": "Luce", "energia elettrica": "Luce", "gas": "Gas", "gas naturale": "Gas", "non determinabile": "Non determinabile"},
    "tipologia_cliente": {"residenziale": "Residenziale", "domestico": "Residenziale", "business": "Business", "impresa": "Business", "non determinabile": "Non determinabile"},
    "tariffa": {"fisso": "Fisso", "prezzo fisso": "Fisso", "variabile": "Variabile", "prezzo indicizzato": "Variabile", "non determinabile": "Non determinabile"},
    "periodicita_quota_commercializzazione": {"mensile": "Mensile", "ogni mese": "Mensile", "annuale": "Annuale", "annuo": "Annuale"},
    "fatturazione": {"mensile": "Mensile", "ogni mese": "Mensile", "bimestrale": "Bimestrale", "non indicata": "Non indicata"},
}


_NULL_LIKE_VALUES = frozenset({"null", "none", "n/a", "na"})


def _normalize_structured_value(value: object) -> str | None:
    """Interpret scalar entity values without changing explicit zero."""
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned or cleaned.casefold() in _NULL_LIKE_VALUES:
            return None
        return cleaned
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _entity_values(entities: list[dict]) -> dict:
    selected: dict[str, tuple[float, str]] = {}
    for entity in entities:
        field = entity["type"].strip()
        if field not in CTE_ENTITIES:
            continue
        text = _normalize_structured_value(entity.get("text"))
        if not text:
            continue
        confidence = float(entity["confidence"]) if entity.get("confidence") is not None else -1.0
        if field not in selected or confidence > selected[field][0]:
            selected[field] = (confidence, text)
    return {field: value for field, (_confidence, value) in selected.items()}


def _choice(value, aliases: dict[str, str], missing):
    if value is None:
        return missing
    key = " ".join(value.split()).casefold()
    if not key:
        return missing
    return aliases.get(key, missing)


def _normalize_choices(values: dict) -> dict:
    normalized = dict(values)
    for field, missing in (("tipo_fornitura", "Non determinabile"), ("tipologia_cliente", "Non determinabile"),
                           ("tariffa", "Non determinabile"), ("periodicita_quota_commercializzazione", None),
                           ("fatturazione", "Non indicata")):
        normalized[field] = _choice(normalized.get(field), _ALIASES[field], missing)
    return normalized


def _number(value):
    if value is None or value == "":
        return None
    text = re.sub(r"[^0-9,.-]", "", str(value).strip().replace("\u00a0", "").replace(" ", ""))
    if not text:
        return None
    if "," in text and "." in text:
        text = text.replace(".", "").replace(",", ".") if text.rfind(",") > text.rfind(".") else text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    elif not text.startswith(("0.", "-0.")) and re.fullmatch(r"-?\d{1,3}(?:\.\d{3})+", text):
        text = text.replace(".", "")
    try:
        return float(text)
    except ValueError:
        return None


def _positive_number(value):
    number = _number(value)
    return number if number is not None and number >= 0 else None


def _economic_value(value, unit, supply_type):
    number = _number(value)
    if number is None:
        return None
    unit_text = f"{unit or ''} {value or ''}".casefold().replace(" ", "")
    if supply_type == "Luce":
        if "mwh" in unit_text:
            return number / 1000
        return number if "kwh" in unit_text else None
    if supply_type == "Gas":
        return number if "smc" in unit_text else None
    return None


def normalize_variable_spread(tariff, raw_value, normalized_value=_UNSET):
    """Default only a genuinely missing variable spread, preserving invalid values."""
    if tariff == "Variabile" and (raw_value is None or (isinstance(raw_value, str) and not raw_value.strip())):
        logger.info("[CTE] spread_kwh assente: applicato default 0")
        return 0.0
    if tariff == "Variabile" and normalized_value is not _UNSET and normalized_value is None:
        raise ScaleDownResponseError(
            "Spread CTE non normalizzabile", category="validation",
            invalid_fields=("spread",), validation_errors=(("spread", "number_parsing"),),
        )
    return raw_value if normalized_value is _UNSET else normalized_value


def _date(value):
    if not value:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(value.strip(), fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _text(value):
    return _normalize_structured_value(value)


def _scope(value, has_price):
    text = (_text(value) or "").casefold()
    if "all" in text or "sintetic" in text:
        return "all_in"
    if "sola" in text or "energia" in text:
        return "energy_only"
    # The extraction contract asks specifically for the component price.
    return "energy_only" if has_price else "unknown"


def _dispatch_mode(data):
    # Dispatch is an electricity-only component.  Gas offers must not be
    # blocked by a missing electric dispatch value.
    if data.get("tipo_fornitura") == "Gas":
        return "not_applicable"
    text = (_text(data.get("dispacciamento_stato")) or "").casefold()
    if "inclus" in text:
        return "included"
    if "non applic" in text:
        return "not_applicable"
    # Only a successfully parsed numeric amount is explicit.  Provider
    # placeholders such as "Non specificato", "Non determinabile", null-like
    # strings, and a bare regulatory label are documentary states, not values.
    if _economic_value(data.get("dispacciamento_importo"), data.get("dispacciamento_unita"), "Luce") is not None:
        return "explicit"
    if _text(data.get("dispacciamento_riferimento_arera")) or "regol" in text:
        return "regulated"
    return "unknown"


def _economic_contract(data, *, candidate_mode: bool = False):
    supply, tariff = data["tipo_fornitura"], data["tariffa"]
    original = _economic_value(data["prezzo_energia_iniziale"], data["unita_prezzo_energia"], supply)
    scope = _scope(data.get("prezzo_perimetro"), original is not None)
    documentary_coefficient = _positive_number(data.get("coefficiente_perdite"))
    coefficient = float(LOW_VOLTAGE_LOSS_COEFFICIENT) if supply == "Luce" else 1.0
    classification = None
    if supply != "Gas" and tariff == "Fisso":
        indication = _text(data.get("perdite_indicazione"))
        classification = classify_fixed_electricity(
            indication=indication, label=_text(data.get("denominazione_prezzo")), scope=scope)

    pure_spread = _economic_value(data.get("spread"), data.get("unita_spread"), supply)
    spread_coefficient = _positive_number(data.get("coefficiente_spread")) or 1.0
    aggregate = _economic_value(data.get("maggiorazione_complessiva"), data.get("unita_maggiorazione_complessiva"), supply)
    if tariff == "Variabile":
        if aggregate is not None:
            normalized_spread = float(normalize_spread(pure_spread, spread_coefficient, aggregate))
        elif pure_spread is not None:
            normalized_spread = float(normalize_spread(pure_spread, spread_coefficient))
        elif _text(data.get("spread")):
            normalized_spread = normalize_variable_spread(tariff, data.get("spread"), pure_spread)
        else:
            normalized_spread = normalize_variable_spread(tariff, data.get("spread"))
    else:
        normalized_spread = None

    fixed_price = None
    if tariff == "Fisso" and original is not None:
        if supply == "Gas":
            fixed_price = original
        elif classification != "ambiguo":
            fixed_price = float(normalize_fixed_price(original, classification, coefficient))

    dispatch_mode = _dispatch_mode(data)
    if candidate_mode and dispatch_mode == "unknown":
        # The approved conventional path does not require a documentary
        # numeric value for regulated electricity components.  This does not
        # invent a provider value: the comparison layer supplies the approved
        # centralized convention once the commercial fields are valid.
        dispatch_mode = "regulated" if supply == "Luce" else "not_applicable"
    dispatch_value = _economic_value(data.get("dispacciamento_importo"), data.get("dispacciamento_unita"), supply)
    additional = _economic_value(data.get("altri_corrispettivi_unitari_totale"), data.get("unita_altri_corrispettivi"), supply) or 0.0
    details = EconomicDetails.model_validate({
        "original_price": {"value": None if original is None else str(original),
                           "unit": _text(data.get("unita_prezzo_energia")),
                           "label": _text(data.get("denominazione_prezzo")), "scope": scope},
        "loss_classification": classification,
        "spread": {"pure": None if pure_spread is None else str(pure_spread),
                   "coefficient": str(spread_coefficient),
                   "normalized": None if normalized_spread is None else str(normalized_spread),
                   "unit": _text(data.get("unita_spread") or data.get("unita_maggiorazione_complessiva")),
                   "status": ("explicit_zero" if pure_spread == 0 else "documented" if pure_spread is not None
                              else "proposed_zero" if tariff == "Variabile" else "unknown")},
        "dispatch": {"mode": dispatch_mode,
                     "value": None if dispatch_value is None else str(dispatch_value),
                     "unit": _text(data.get("dispacciamento_unita")),
                     "regulatory_reference": _text(data.get("dispacciamento_riferimento_arera"))},
        "reference_index": _text(data.get("indice_mercato")),
        "documentary_formula": _text(data.get("formula_documentale")),
        "evidence": {"text": _text(data.get("evidenza_economica"))},
        "review_status": ("insufficient" if classification == "ambiguo" or dispatch_mode == "unknown"
                          else "normalized"),
        "warning": ("Perdite non specificate: prezzo considerato netto secondo la convenzione NET BILLY."
                    if classification == "netto_presunto" else None),
    })
    result = {
        "prezzo_kwh": fixed_price, "spread": normalized_spread,
        "index_coefficient": _positive_number(data.get("coefficiente_indice")) or 1.0,
        "loss_coefficient": coefficient,
        "additional_unit_cost": additional,
        "economic_details": details.model_dump(mode="json"),
    }
    if candidate_mode:
        result["documentary_loss_coefficient"] = documentary_coefficient
    return result


def _validation_error(error: ValidationError, duration_ms):
    validation_errors = tuple(sorted({
        (".".join(str(part) for part in item["loc"]), str(item["type"])) for item in error.errors()
    }))
    raise ScaleDownResponseError(
        "Dati ScaleDown non conformi al contratto CTE", category="validation", duration_ms=duration_ms,
        invalid_fields=tuple(field for field, _kind in validation_errors), validation_errors=validation_errors,
    ) from error


def extract_cte(file_bytes: bytes, *, profile: str = "legacy") -> dict:
    """Extract one CTE using the selected operational profile.

    ``legacy`` is intentionally the default.  The candidate profile is opt-in
    and only changes the ScaleDown extraction contract; normalization and the
    economic model remain the same deterministic application code.
    """
    adapter_metadata = None
    if profile == "candidate_v2":
        from candidate_parser_adapter import adapt_entities, canonical_loss_inclusion
        from extraction_profiles import candidate_profile

        selected_profile = candidate_profile()
        raw_entities = extract_pdf(
            file_bytes, dict(selected_profile.entities), instruction=selected_profile.prompt
        )
        adapted = adapt_entities(raw_entities)
        entities = adapted["selected_entities"]
        adapter_metadata = {
            "profile_id": selected_profile.profile_id,
            "entity_count": len(selected_profile.entities),
            "received_count": len(raw_entities),
            "duplicates": adapted["duplicates"],
            "unrecognized_count": len(adapted["unrecognized"]),
            "loss_inclusion": canonical_loss_inclusion(adapted)[0],
        }
        canonical_inclusion = canonical_loss_inclusion(adapted)[0]
    elif profile == "legacy":
        entities = extract_pdf(file_bytes, CTE_ENTITIES)
    else:
        raise ValueError(f"Profilo CTE non supportato: {profile}")
    try:
        raw = CTERawExtraction.model_validate(_normalize_choices(_entity_values(entities)))
    except ValidationError as error:
        _validation_error(error, getattr(entities, "duration_ms", None))
    data = raw.model_dump()
    if profile == "candidate_v2":
        # Feed only the canonical semantic classification into the economic
        # normalizer; the raw/provider value remains preserved in the profile
        # metadata and is never rewritten in cache.
        if canonical_inclusion == "excluded":
            data["perdite_indicazione"] = "Perdite escluse"
        elif canonical_inclusion == "included":
            data["perdite_indicazione"] = "Perdite incluse"
    fixed_cost = _number(data["quota_commercializzazione"])
    if fixed_cost is not None and data["periodicita_quota_commercializzazione"] == "Annuale":
        fixed_cost /= 12
    validity = normalize_cte_validity({"valid_from": _date(data["valid_from"]), "valid_until": _date(data["valid_until"])})
    extra = []
    if _text(data["condizioni_particolari"]):
        extra.append(_text(data["condizioni_particolari"]))
    if _text(data["prezzo_energia_rinnovo"]):
        extra.append(f"Prezzo rinnovo: {_text(data['prezzo_energia_rinnovo'])}")
    if _text(data["dispacciamento_importo"]):
        unit = f" {_text(data['dispacciamento_unita'])}" if _text(data["dispacciamento_unita"]) else ""
        extra.append(f"Dispacciamento: {_text(data['dispacciamento_importo'])}{unit}")
    elif _text(data["dispacciamento_riferimento_arera"]):
        extra.append(f"Dispacciamento ARERA: {_text(data['dispacciamento_riferimento_arera'])}")
    other_notes = "; ".join(extra) or None
    economics = _economic_contract(data, candidate_mode=profile == "candidate_v2")
    if profile == "candidate_v2":
        economics["economic_details"]["extraction_profile"] = "candidate_v2"
    result = {
        "fornitore": _text(data["fornitore"]), "nome_offerta": _text(data["nome_offerta"]),
        "tipologia_cliente": data["tipologia_cliente"], "tariffa": data["tariffa"],
        **economics,
        "costo_fisso": fixed_cost, **validity, "vincoli": _text(data["vincoli"]),
        "tipo_fornitura": data["tipo_fornitura"], "min_power_kw": _positive_number(data["min_power_kw"]),
        "max_power_kw": _positive_number(data["max_power_kw"]), "fatturazione": data["fatturazione"],
        "recesso_anticipato": _text(data["recesso_anticipato"]) or "Non indicato",
        "altre_note": other_notes,
        "notes": format_cte_notes(data["fatturazione"], data["recesso_anticipato"], other_notes, data["vincoli"]),
    }
    if adapter_metadata is not None:
        adapter_metadata["documentary_loss_coefficient"] = economics["documentary_loss_coefficient"]
        result["extraction_profile"] = adapter_metadata
    return result
