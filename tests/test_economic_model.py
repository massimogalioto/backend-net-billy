import json
import unittest
from decimal import Decimal
from unittest.mock import MagicMock, patch

import confronto
import cte_extraction
import salva_offerta_endpoint
import database_service
from economic_model import compose_unit_price
from salva_offerta_endpoint import OffertaInput
from scaledown_provider import ScaleDownEntities


class EconomicModelTests(unittest.TestCase):
    def test_offline_full_pipeline_preserves_every_economic_field(self):
        raw = ScaleDownEntities([
            {"type": key, "text": value, "confidence": .9}
            for key, value in {
                "tipo_fornitura": "Luce", "tipologia_cliente": "Business", "tariffa": "Variabile",
                "fornitore": "Synthetic", "nome_offerta": "Pipeline", "indice_mercato": "PUN",
                "spread": "0,0286", "unita_spread": "EUR/kWh",
                "maggiorazione_complessiva": "0,039477", "unita_maggiorazione_complessiva": "EUR/kWh",
                "coefficiente_indice": "1,10", "dispacciamento_stato": "Incluso",
                "quota_commercializzazione": "120", "periodicita_quota_commercializzazione": "Annuale",
            }.items()
        ], 1)
        with patch.object(cte_extraction, "extract_pdf", return_value=raw):
            extracted = cte_extraction.extract_cte(b"%PDF")
        offer = OffertaInput(**extracted)
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = {"id": "saved"}
        with patch.object(database_service, "_connection", return_value=connection), patch(
            "plan_service.ensure_active_cte_capacity"):
            database_service.insert_offer(offer.model_dump(), tenant_id="tenant")
        sql, params = cursor.execute.call_args.args
        self.assertIn("economic_details", sql)
        persisted = json.loads(params[12])
        self.assertEqual((params[9], params[10], params[11]), (1.1, 1.1, 0.0))
        self.assertEqual(persisted["spread"]["pure"], "0.0286")
        row = {"id": "saved", "supplier": "Synthetic", "offer_name": "Pipeline",
               "customer_type": "Business", "supply_type": "Luce", "tariff_type": "Variabile",
               "fixed_price_kwh": None, "spread_kwh": offer.spread, "monthly_fixed_cost": 10,
               "index_coefficient": 1.1, "loss_coefficient": 1, "additional_unit_cost": 0,
               "economic_details": persisted, "valid_from": None, "valid_until": None,
               "source_cte": None, "notes": None, "min_power_kw": None, "max_power_kw": None,
               "pdf_filename": None, "pdf_content_type": None, "pdf_object_key": None}
        model = database_service._offer_fields(row)
        self.assertEqual(model["Economic details"]["review_status"], "normalized")
        self.assertEqual(model["Economic details"]["spread"]["status"], "documented")
        self.assertEqual(model["Economic details"]["dispatch"]["mode"], "regulated")
        unit = compose_unit_price(supply_type="Luce", tariff_type="Variabile", market_price="0.1",
            index_coefficient=model["Index coefficient"], spread=model["Spread €/kWh"],
            additional_unit_cost=model["Additional unit cost"],
            economic_details=model["Economic details"])
        self.assertEqual(unit, Decimal("0.161477"))
        bill = {"kwh_totali": 100, "mesi_bolletta": 1, "spesa_vendita_energia": 30,
                "quota_fissa_vendita": 10, "tipo_fornitura": "Luce",
                "tipologia_cliente": "Business", "data_riferimento": "2026-12-02"}
        with patch.object(confronto, "get_offerte", return_value=[{"id": "saved", "fields": model}]), patch.object(
                confronto, "get_prezzo_mercato", return_value={"prezzo_medio": 0.1}):
            compared = confronto.confronta_offerte(bill)
        self.assertEqual(compared[0]["prezzo_kwh"], 0.1615)
        self.assertEqual(compared[0]["economic_status"], "normalized")


class FixedPriceImportTests(unittest.TestCase):
    def test_selected_documentary_price_survives_preview_and_save(self):
        cases = (
            ("Alperia pair 0.1490 / 0.1639", "Luce", "0.1490", "Prezzo netto", "Perdite escluse", "netto_esplicito", 0.1490),
            ("Sorgenia pair 0.1645 / 0.1810", "Luce", "0.1645", "Monorario netto", "Perdite escluse", "netto_esplicito", 0.1645),
            ("net only", "Luce", "0.20", "Prezzo netto", "Perdite escluse", "netto_esplicito", 0.20),
            ("gross only", "Luce", "0.22", "Prezzo lordo", "Perdite incluse", "lordo_esplicito", 0.20),
            ("unspecified", "Luce", "0.20", "Prezzo Luce", None, "netto_presunto", 0.20),
            ("contradictory", "Luce", "0.22", "Prezzo Luce", "Perdite incluse e perdite escluse", "ambiguo", None),
            ("gas", "Gas", "0.52", "Prezzo Gas", None, None, 0.52),
        )
        user = type("User", (), {"tenant_id": "tenant"})()
        for profile in ("legacy", "candidate_v2"):
            for name, supply, original, label, inclusion, classification, net in cases:
                with self.subTest(profile=profile, case=name):
                    values = {
                        "tipo_fornitura": supply, "tariffa": "Fisso", "tipologia_cliente": "Business",
                        "fornitore": "Synthetic", "nome_offerta": name,
                        "prezzo_energia_iniziale": original, "denominazione_prezzo": label,
                        "unita_prezzo_energia": "EUR/kWh" if supply == "Luce" else "EUR/Smc",
                        "prezzo_energia_rinnovo": "0.0531", "dispacciamento_stato": "Non applicabile",
                    }
                    if inclusion is not None:
                        values["perdite_indicazione"] = inclusion
                    reply = [{"type": key, "text": value} for key, value in values.items()]
                    with patch.object(cte_extraction, "extract_pdf", return_value=reply) as extract:
                        extracted = cte_extraction.extract_cte(b"%PDF", profile=profile)
                    instructions = extract.call_args.args[1]
                    self.assertIn("esplicitamente al netto", instructions["prezzo_energia_iniziale"])
                    self.assertIn("stesso prezzo", instructions["perdite_indicazione"])
                    details = extracted["economic_details"]
                    self.assertEqual(Decimal(details["original_price"]["value"]), Decimal(original))
                    self.assertEqual(details["original_price"]["label"], label)
                    self.assertEqual(details["loss_classification"], classification)
                    self.assertIsNone(extracted["spread"])
                    if net is None:
                        self.assertIsNone(extracted["prezzo_kwh"])
                        with patch.object(salva_offerta_endpoint, "insert_offer") as insert:
                            self.assertEqual(salva_offerta_endpoint.normalizza(extracted, user).status_code, 422)
                            self.assertEqual(salva_offerta_endpoint.salva(extracted, user).status_code, 422)
                        insert.assert_not_called()
                        continue
                    self.assertAlmostEqual(extracted["prezzo_kwh"], net)
                    if classification == "netto_presunto":
                        self.assertTrue(details["warning"])
                    first = salva_offerta_endpoint.normalizza(extracted, user)["offerta"]
                    second = salva_offerta_endpoint.normalizza(first, user)["offerta"]
                    self.assertEqual(first, second)
                    with patch.object(salva_offerta_endpoint, "find_duplicate_cte_offer", return_value=None), patch.object(
                        salva_offerta_endpoint, "ensure_active_cte_capacity"
                    ), patch.object(salva_offerta_endpoint, "insert_offer", return_value="saved") as insert:
                        self.assertTrue(salva_offerta_endpoint.salva(second, user)["successo"])
                    saved = insert.call_args.args[0]
                    self.assertAlmostEqual(saved["prezzo_kwh"], net)
                    self.assertEqual(saved["economic_details"], details)
