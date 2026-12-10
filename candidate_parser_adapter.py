"""Lossless bridge from candidate ScaleDown entities to the legacy CTE schema."""
from __future__ import annotations

from collections import Counter
import re
from typing import Any

_LOSS_EXCLUDED = frozenset({
    "nette", "netto", "al netto delle perdite", "perdite escluse", "escluse", "senza perdite",
})
_LOSS_INCLUDED = frozenset({
    "lorde", "lordo", "al lordo delle perdite", "perdite incluse", "perdite di rete incluse",
    "incluse", "comprensive delle perdite", "comprensivo delle perdite",
})


def value_state(value: Any) -> str:
    if value is None:
        return "not_reported"
    if isinstance(value, bool):
        return "known"
    if isinstance(value, (int, float)):
        return "explicit_zero" if value == 0 else "known"
    if isinstance(value, str):
        text = value.strip()
        lowered = text.casefold()
        if not text:
            return "not_reported"
        if lowered in {"n/a", "na", "non applicabile", "non applicabile."}:
            return "not_applicable"
        if lowered in {"null", "none"}:
            return "unknown"
        if text in {"0", "0.0", "0,0"}:
            return "explicit_zero"
        return "known"
    return "invalid"


def adapt_entities(raw_entities: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for occurrence in raw_entities:
        kind = occurrence.get("type")
        if not isinstance(kind, str) or not kind:
            grouped.setdefault("__unrecognized__", []).append({"raw": occurrence, "state": "invalid"})
            continue
        grouped.setdefault(kind, []).append({
            "value": occurrence.get("text"),
            "state": value_state(occurrence.get("text")),
            "confidence": occurrence.get("confidence"),
            "raw": occurrence,
        })

    duplicates = {"identical": [], "conflicting": []}
    selected: list[dict[str, Any]] = []
    for kind, values in grouped.items():
        if kind == "__unrecognized__":
            continue
        states = [(item["state"], item["value"]) for item in values]
        if len(values) > 1:
            (duplicates["identical"] if len(set(states)) == 1 else duplicates["conflicting"]).append(kind)
        known = [item for item in values if item["state"] in {"known", "explicit_zero"}]
        if known:
            best = max(known, key=lambda item: item.get("confidence") if isinstance(item.get("confidence"), (int, float)) else -1)
            selected.append(best["raw"])

    return {
        "entities": grouped,
        "selected_entities": selected,
        "duplicates": duplicates,
        "unrecognized": grouped.get("__unrecognized__", []),
        "economic_calculation": "not_performed",
    }


def canonical_loss_inclusion(adapted: dict[str, Any]) -> tuple[str, bool]:
    classifications: set[str] = set()
    for item in adapted.get("entities", {}).get("perdite_indicazione", []):
        value = item.get("value")
        if not isinstance(value, str):
            continue
        normalized = re.sub(r"\s+", " ", value.casefold().strip()).rstrip(" .;:")
        if normalized in _LOSS_EXCLUDED:
            classifications.add("excluded")
        elif normalized in _LOSS_INCLUDED:
            classifications.add("included")
    if len(classifications) != 1:
        return "unknown", len(classifications) > 1
    return next(iter(classifications)), False
