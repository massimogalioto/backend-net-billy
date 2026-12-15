"""Offline contract tests for the opt-in operational candidate profile."""
import io
import os
import types
import unittest
from unittest.mock import patch

import cte_extraction
import cte_pipeline


PDF = b"%PDF-1.7 candidate-fixture"


def _entity(kind, value, confidence=0.99):
    return {"type": kind, "text": value, "confidence": confidence}


class OperationalCandidateIntegrationTests(unittest.TestCase):
    def test_candidate_profile_is_opt_in_and_sends_47_entities(self):
        raw = [
            _entity("tipo_fornitura", "Luce"), _entity("tipologia_cliente", "Domestico"),
            _entity("tariffa", "Fisso"), _entity("fornitore", "Test Energia"),
            _entity("nome_offerta", "Test BT"), _entity("prezzo_energia_iniziale", "0,179"),
            _entity("unita_prezzo_energia", "€/kWh"), _entity("perdite_indicazione", "Nette"),
            _entity("livello_tensione", "Bassa tensione"), _entity("quota_commercializzazione", "180"),
            _entity("periodicita_quota_commercializzazione", "Annuale"),
        ]
        with patch.dict(os.environ, {"NET_BILLY_CTE_EXTRACTION_PROFILE": "candidate_v2"}), \
             patch.object(cte_extraction, "extract_pdf", return_value=raw) as extract:
            result = cte_extraction.extract_cte(PDF, profile="candidate_v2")
        self.assertEqual(len(extract.call_args.args[1]), 47)
        self.assertIn("Estrai dal PDF", extract.call_args.kwargs["instruction"])
        self.assertEqual(result["extraction_profile"]["entity_count"], 47)
        self.assertEqual(result["extraction_profile"]["loss_inclusion"], "excluded")
        self.assertEqual(result["tipo_fornitura"], "Luce")
        self.assertEqual(result["economic_details"]["dispatch"]["mode"], "regulated")
        self.assertEqual(result["economic_details"]["review_status"], "normalized")
        self.assertEqual(result["economic_details"]["loss_classification"], "netto_esplicito")
