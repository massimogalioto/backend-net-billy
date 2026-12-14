import json
import unittest
from decimal import Decimal
from unittest.mock import MagicMock, patch

import confronto
import cte_extraction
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
        self.assertEqual(model["Economic details"]["dispatch"]["mode"], "included")
        unit = compose_unit_price(supply_type="Luce", tariff_type="Variabile", market_price="0.1",
            index_coefficient=model["Index coefficient"], spread=model["Spread €/kWh"],
            additional_unit_cost=model["Additional unit cost"],
            economic_details=model["Economic details"])
        self.assertEqual(unit, Decimal("0.149477"))
        bill = {"kwh_totali": 100, "mesi_bolletta": 1, "spesa_vendita_energia": 30,
                "quota_fissa_vendita": 10, "tipo_fornitura": "Luce",
                "tipologia_cliente": "Business", "data_riferimento": "2026-12-02"}
        with patch.object(confronto, "get_offerte", return_value=[{"id": "saved", "fields": model}]), patch.object(
                confronto, "get_prezzo_mercato", return_value={"prezzo_medio": 0.1}):
            compared = confronto.confronta_offerte(bill)
        self.assertEqual(compared[0]["prezzo_kwh"], 0.1495)
        self.assertEqual(compared[0]["economic_status"], "normalized")
