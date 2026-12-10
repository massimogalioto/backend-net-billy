"""Operational extraction profiles shared by the API and Quality Lab.

The legacy profile remains the default.  The candidate profile is opt-in and
contains only extraction metadata; economic calculations stay in
``economic_model``.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any, Mapping

from cte_extraction import CTE_ENTITIES

LEGACY_PROFILE_ID = "cte-v1-legacy"
CANDIDATE_PROFILE_ID = "cte-v2-candidate-2026-12-09"
LEGACY_PROMPT = "Extract the requested entities from the PDF without inventing missing values."

_CANDIDATE_ADDITIONS: dict[str, str] = {
    "sbilanciamento_stato": "Classifica lo sbilanciamento come presente, assente documentato, non applicabile, non riportato, sconosciuto o ambiguo. Non usare zero come default.",
    "sbilanciamento_formula": "Formula contrattuale documentale dello sbilanciamento, senza eseguirla o completarla.",
    "sbilanciamento_indice": "Indice di riferimento esplicitamente associato allo sbilanciamento.",
    "sbilanciamento_unita": "Unità documentale dello sbilanciamento, preservata come scritta.",
    "sbilanciamento_periodicita": "Periodicità documentale dello sbilanciamento, se esplicita.",
    "mercato_capacita_importo": "Importo numerico documentale del mercato capacità, solo se riportato esplicitamente.",
    "mercato_capacita_unita": "Unità documentale dell'importo del mercato capacità.",
    "mercato_capacita_stato": "Stato del mercato capacità: presente, non previsto, regolato senza valore numerico, non applicabile, non riportato o sconosciuto.",
    "mercato_capacita_periodo": "Periodo di riferimento documentale del mercato capacità, senza derivazioni.",
    "reintegrazione_oneri_importo": "Importo documentale della reintegrazione oneri, incluso lo zero solo se esplicito.",
    "reintegrazione_oneri_stato": "Stato documentale della reintegrazione oneri: esplicito, non applicabile, non riportato, sconosciuto o ambiguo.",
}

_CANDIDATE_PROMPT = """Estrai dal PDF esclusivamente le entità richieste e restituisci il formato strutturato previsto.
Conserva il testo e l'unità documentale originali. Distingui sempre valore esplicito,
zero esplicito, non applicabile, non riportato, sconosciuto, ambiguo e rinvio a fonte
esterna. Quando il formato lo consente usa JSON null per un valore non presente; non
usare la stringa null nei campi numerici. Non calcolare, convertire, aggregare o
riconciliare formule. Non inventare componenti.

Per prezzi, spread e perdite separa il valore originale, l'eventuale valore netto o
lordo esplicitamente documentato e l'indicazione su quali componenti includano le
perdite. Per sbilanciamento, dispacciamento, capacità e altri corrispettivi conserva
natura, stato, unità, periodicità, formula o riferimento normativo e indicazione di
inclusione negli aggregati. Un corrispettivo regolato senza importo numerico resta
presente ma non determinabile. Mantieni separate formula commerciale, formula
aggregata e componenti dettagliate. Per entità scalari ripetute conserva le occorrenze
senza sommarle e senza scegliere arbitrariamente tra valori conflittuali.
"""


@dataclass(frozen=True)
class ExtractionProfile:
    profile_id: str
    prompt: str
    entities: Mapping[str, str]
    cache_namespace: str
    extraction_schema_version: str
    document_preparation_version: str
    operational_default: bool = False

    def descriptor(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "prompt": self.prompt,
            "entities": dict(self.entities),
            "cache_namespace": self.cache_namespace,
            "extraction_schema_version": self.extraction_schema_version,
            "document_preparation_version": self.document_preparation_version,
            "operational_default": self.operational_default,
        }


def legacy_profile() -> ExtractionProfile:
    return ExtractionProfile(
        LEGACY_PROFILE_ID, LEGACY_PROMPT, dict(CTE_ENTITIES), "scaledown", "cte-v1", "1", True
    )


def candidate_profile() -> ExtractionProfile:
    entities = dict(CTE_ENTITIES)
    entities.update(_CANDIDATE_ADDITIONS)
    return ExtractionProfile(
        CANDIDATE_PROFILE_ID, _CANDIDATE_PROMPT, entities,
        "scaledown_v2", "cte-v2-candidate", "1", False,
    )


def get_profile(profile_id: str = LEGACY_PROFILE_ID) -> ExtractionProfile:
    if profile_id == LEGACY_PROFILE_ID:
        return legacy_profile()
    if profile_id == CANDIDATE_PROFILE_ID:
        return candidate_profile()
    raise ValueError(f"Unknown extraction profile: {profile_id}")


def profile_hash(profile: ExtractionProfile) -> str:
    canonical = json.dumps(profile.descriptor(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
