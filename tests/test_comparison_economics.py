"""Economic regression tests: no database, AI or third-party packages needed."""
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch


def load_comparison():
    database = types.ModuleType("database_service")
    database.get_offerte = Mock()
    market = types.ModuleType("market_price_service")
    market.MarketPriceError = type("MarketPriceError", (RuntimeError,), {})
    market.get_prezzo_mercato = Mock()
    spec = importlib.util.spec_from_file_location(
        "economic_comparison", Path(__file__).resolve().parents[1] / "confronto.py"
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"database_service": database, "market_price_service": market}):
        spec.loader.exec_module(module)
    return module


comparison = load_comparison()
BILL = dict(kwh_totali=459, mesi_bolletta=2, spesa_materia_energia=127.06,
            spesa_vendita_energia=105.09, quota_fissa_vendita=8.34,
            tipo_fornitura="Luce", tipologia_cliente="Residenziale",
            data_riferimento="2026-10-05")


def offer(name, price, fixed):
    return {"id": name, "fields": {"id_offerta": name, "Nome offerta": name,
            "Tipo tariffa": "Fisso", "Prezzo fisso €/kWh": price,
            "Costo fisso mensile": fixed}}


class EconomicsTests(unittest.TestCase):
    def compare(self, bill=BILL, offers=None, disp=0.038):
        with patch.object(comparison, "get_offerte", return_value=offers or [
            offer("A", 0.149, 12), offer("B", 0.174, 12.11)
        ]), patch.object(comparison, "get_prezzo_mercato", return_value={"prezzo_medio": 0.1, "disp": disp}):
            return comparison.confronta_offerte(bill)

    def test_requested_bill_and_two_fixed_offers(self):
        results = self.compare()
        current_monthly = BILL["spesa_vendita_energia"] / BILL["mesi_bolletta"] + BILL["quota_fissa_vendita"]
        self.assertAlmostEqual(current_monthly, 60.885)
        for result, name, cost, monthly, annual in zip(
            results, ("A", "B"), (49.62, 56.04), (11.27, 4.85), (135.24, 58.18)
        ):
            with self.subTest(offer=name):
                self.assertEqual(result["nome_offerta"], name)
                self.assertAlmostEqual(result["totale_simulato"], cost, places=2)
                self.assertAlmostEqual(-result["differenza_mensile"], monthly, places=2)
                self.assertAlmostEqual(result["risparmio_annuo"], annual, places=2)
                self.assertEqual(result["tipo_differenza"], "Risparmio")
        # Percentage and annual savings use unrounded amounts.
        self.assertAlmostEqual(results[0]["percentuale"], 18.51, places=2)
        self.assertAlmostEqual(results[1]["percentuale"], 7.96, places=2)
        self.assertNotEqual(results[1]["risparmio_annuo"], 4.85 * 12)

    def test_network_total_does_not_affect_savings(self):
        self.assertEqual(self.compare(), self.compare({**BILL, "spesa_materia_energia": 9999}))

    def test_fixed_offer_does_not_add_market_dispatch(self):
        self.assertEqual(self.compare(disp=0), self.compare(disp=0.5))

    def test_missing_sales_component_cannot_fall_back_to_total(self):
        bill = {key: value for key, value in BILL.items() if key != "spesa_vendita_energia"}
        with self.assertRaises(KeyError):
            self.compare(bill)

    def test_more_expensive_offer_has_negative_annual_savings(self):
        result = self.compare(offers=[offer("Expensive", 0.3, 12)])[0]
        self.assertGreater(result["differenza_mensile"], 0)
        self.assertLess(result["risparmio_annuo"], 0)
        self.assertEqual(result["tipo_differenza"], "Spesa in più")

    def test_variable_offer_keeps_market_price_spread_and_dispatch(self):
        variable = {"id": "Variable", "fields": {"Tipo tariffa": "Variabile",
                    "Spread €/kWh": 0.015, "Costo fisso mensile": 12}}
        result = self.compare(offers=[variable], disp=0.02)[0]
        self.assertAlmostEqual(result["totale_simulato"], 42.98, places=2)

    def test_comparison_exposes_offer_expiry_without_changing_economics(self):
        expiring = offer("Expiry", 0.149, 12)
        expiring["fields"]["valid_until"] = "2026-10-31"
        self.assertEqual(self.compare(offers=[expiring])[0]["valid_until"], "2026-10-31")

    def test_incomplete_fixed_offers_are_skipped_for_both_commodities(self):
        for supply in ("Luce", "Gas"):
            bill = {**BILL, "tipo_fornitura": supply}
            valid = offer("valid", 0.149, 12)
            invalid = offer("invalid", None, 12)
            with self.subTest(supply=supply), patch.object(
                comparison, "get_offerte", return_value=[invalid, valid]
            ), patch.object(comparison, "get_prezzo_mercato") as market:
                self.assertEqual([row["id"] for row in comparison.confronta_offerte(bill)], ["valid"])
                if supply == "Luce":
                    market.assert_called_once_with("Luce", bill["data_riferimento"])
                else:
                    market.assert_not_called()

    def test_bill_conventional_estimate_is_profile_independent_and_diagnostic(self):
        bill = {**BILL, "kwh_totali": 2000, "spesa_vendita_energia": 500,
                "quota_fissa_vendita": 20}
        results = []
        for profile in ("legacy", "candidate_v2"):
            with patch.dict("os.environ", {"NET_BILLY_CTE_EXTRACTION_PROFILE": profile}), patch.object(
                comparison, "get_offerte", return_value=[offer("A", 0.1645, 18)]
            ), patch.object(comparison, "get_prezzo_mercato", return_value={"prezzo_medio": 0.120}), patch.object(
                comparison, "normalize_electricity_bill_conventional",
                wraps=comparison.normalize_electricity_bill_conventional,
            ) as normalize:
                results.append(comparison.confronta_offerte(bill)[0])
                self.assertEqual(str(normalize.call_args.kwargs["imbalance_unit_eur_kwh"].normalize()), "0.00132")
                self.assertEqual(normalize.call_args.kwargs["fixed_sales_eur"], 0)
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0]["bill_normalization_status"], "conventional_calculable")
        self.assertEqual(results[0]["bill_commercial_net_price"], 0.21516364)
        self.assertEqual(results[0]["totale_simulato"], 198.95)
        self.assertEqual(results[0]["risparmio_annuo"], 852.60)
        self.assertEqual(bill["quota_fissa_vendita"], 20)

    def test_missing_pun_and_zero_consumption_leave_fixed_offer_ranked(self):
        for consumption in (0, BILL["kwh_totali"]):
            with self.subTest(consumption=consumption), patch.object(
                comparison, "get_offerte", return_value=[offer("A", 0.1645, 18)]
            ), patch.object(
                comparison, "get_prezzo_mercato", side_effect=comparison.MarketPriceError("PUN non disponibile")
            ) as market:
                result = comparison.confronta_offerte({**BILL, "kwh_totali": consumption})[0]
                self.assertIsNone(result["bill_commercial_net_price"])
                self.assertEqual(result["bill_normalization_status"], "conventional_unavailable")
                self.assertEqual(market.call_count, int(consumption > 0))

    def test_multiple_incomplete_and_non_finite_fixed_offers_return_empty(self):
        invalid = [offer("null", None, 12), offer("nan", float("nan"), 12),
                   offer("infinite", float("inf"), 12)]
        with patch.object(comparison, "get_offerte", return_value=invalid), patch.object(
            comparison, "get_prezzo_mercato"
        ) as market:
            self.assertEqual(comparison.confronta_offerte(BILL), [])
            market.assert_not_called()

    def test_null_spread_is_skipped_but_zero_spread_is_valid(self):
        variable = lambda name, spread: {"id": name, "fields": {
            "id_offerta": name, "Nome offerta": name, "Tipo tariffa": "Variabile",
            "Spread €/kWh": spread, "Costo fisso mensile": 12,
        }}
        with patch.object(comparison, "get_offerte", return_value=[
            variable("missing", None), variable("zero", 0)
        ]), patch.object(comparison, "get_prezzo_mercato", return_value={
            "prezzo_medio": 0.1, "disp": 0.02
        }) as market:
            results = comparison.confronta_offerte(BILL)
        self.assertEqual([row["id"] for row in results], ["zero"])
        market.assert_called_once()

    def test_market_unavailable_excludes_only_variable_offers(self):
        variable = {"id": "variable", "fields": {"id_offerta": "variable",
                    "Tipo tariffa": "Variabile", "Spread €/kWh": 0.01,
                    "Costo fisso mensile": 12}}
        with patch.object(comparison, "get_offerte", return_value=[variable, offer("fixed", 0.149, 12)]), patch.object(
            comparison, "get_prezzo_mercato",
            side_effect=comparison.MarketPriceError("PUN non disponibile")
        ) as market:
            results = comparison.confronta_offerte(BILL)
        self.assertEqual([row["id"] for row in results], ["fixed"])
        market.assert_called_once()


if __name__ == "__main__":
    unittest.main()
