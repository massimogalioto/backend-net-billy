from datetime import date
import unittest
from unittest.mock import patch

import confronto


BILL = {"kwh_totali": 100, "mesi_bolletta": 1, "spesa_vendita_energia": 50,
        "quota_fissa_vendita": 10, "tipo_fornitura": "Luce",
        "tipologia_cliente": "Business", "data_riferimento": "2026-12-02"}


def details(*, mode="included", value=None, loss=None, review="normalized",
            spread_status="documented", reference_index=None, extraction_profile=None):
    return {"schema_version": 1,
            "original_price": {"value": None, "unit": None, "label": None, "scope": "unknown"},
            "loss_classification": loss,
            "spread": {"pure": None, "coefficient": "1", "normalized": None,
                       "unit": None, "status": spread_status},
            "dispatch": {"mode": mode, "value": value, "unit": None,
                         "regulatory_reference": None},
            "reference_index": reference_index, "documentary_formula": None,
            "documentary_components": [], "evidence": {"page": None, "text": None},
            "review_status": review, "warning": None,
            "extraction_profile": extraction_profile}


def offer(identifier, tariff="Fisso", fixed=.2, spread=None, *, economic=None,
          index=1, loss=1, additional=0, fixed_cost=10):
    return {"id": identifier, "fields": {"id_offerta": identifier,
        "Fornitore": "Test", "Nome offerta": identifier, "Tipo tariffa": tariff,
        "Prezzo fisso €/kWh": fixed, "Spread €/kWh": spread,
        "Costo fisso mensile": fixed_cost, "Index coefficient": index,
        "Loss coefficient": loss, "Additional unit cost": additional,
        "Economic details": economic if economic is not None else {},
        "min_power_kw": None, "max_power_kw": None}}


class EconomicComparisonIntegrationTests(unittest.TestCase):
    def compare(self, offers, *, bill=None, market=.1, charge=.01):
        with patch.object(confronto, "get_offerte", return_value=offers), patch.object(
            confronto, "get_prezzo_mercato", return_value={"prezzo_medio": market}), patch.object(
            confronto, "get_corrispettivo_centralizzato", return_value={
                "valore": charge, "data_riferimento": date(2026, 11, 15)}):
            return confronto.confronta_offerte(bill or BILL)

    def test_gas_never_gets_electric_losses_and_ccr_is_independent(self):
        bill = {**BILL, "tipo_fornitura": "Gas"}
        fixed = offer("gas-fixed", fixed=.8, economic=details(mode="included"), loss=1.1, additional=.0531)
        fixed_ccr = offer("gas-fixed-ccr", fixed=.8, economic=details(mode="regulated"), loss=1.1)
        variable = offer("gas-variable", "Variabile", None, .01,
                         economic=details(mode="regulated", reference_index="PSV"), additional=.001)
        results = {row["id"]: row for row in self.compare([fixed, fixed_ccr, variable], bill=bill, market=.8, charge=.035)}
        self.assertEqual(results["gas-fixed"]["prezzo_kwh"], .8)
        self.assertEqual(results["gas-fixed-ccr"]["prezzo_kwh"], .835)
        self.assertEqual(results["gas-variable"]["prezzo_kwh"], .845)
        self.assertTrue(all(row["unita_prezzo"] == "EUR/Smc" for row in results.values()))

    def test_light_ignores_historical_dispatch_and_additional_cost(self):
        rows = [
            offer(profile, economic=details(mode="explicit", value=dispatch, extraction_profile=profile),
                  loss=1.1, additional=additional)
            for profile, dispatch, additional in (("legacy", "0.0025", .0531), ("candidate_v2", "0.0200", .001))
        ]
        with patch.dict("os.environ", {"NET_BILLY_CTE_EXTRACTION_PROFILE": "legacy"}), patch.object(
            confronto, "get_offerte", return_value=rows
        ), patch.object(confronto, "get_prezzo_mercato", return_value={"prezzo_medio": .12}), patch.object(
            confronto, "get_corrispettivo_centralizzato"
        ) as charge:
            results = confronto.confronta_offerte(BILL)
        charge.assert_not_called()
        self.assertEqual([row["prezzo_kwh"] for row in results], [.232, .232])
