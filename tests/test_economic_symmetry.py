from decimal import Decimal
import os
import unittest
from unittest.mock import patch

import confronto
import bolletta_extraction
from economic_model import (
    EconomicDetails,
    compose_unit_price,
    conventional_cte_unit_price,
    normalize_bill_for_comparison,
)
from scaledown_provider import ScaleDownEntities


def verified_bill(*, sales=150, fixed=30, included=None):
    return {
        "kwh_totali": 500, "mesi_bolletta": 2,
        "spesa_vendita_energia": sales, "quota_fissa_vendita": fixed / 2,
        "tipo_fornitura": "Luce", "tipologia_cliente": "Residenziale",
        "data_riferimento": "2026-12-10",
        "economic_scope": {
            "status": "verified",
            "sales_includes": included or {
                "imbalance": True, "dispatch": True, "capacity": True, "additional": True,
            },
            "sales_includes_fixed": True,
            "imbalance_unit_eur_kwh": 0,
            "additional_unit_cost_eur_kwh": 0,
        },
    }


def candidate_details(loss="netto_esplicito", tariff="Fisso", index="PUN"):
    return EconomicDetails.model_validate({
        "loss_classification": loss,
        "spread": {"pure": "0", "normalized": "0", "status": "explicit_zero"},
        "dispatch": {"mode": "regulated" if tariff == "Fisso" else "regulated"},
        "reference_index": index if tariff == "Variabile" else None,
        "review_status": "normalized", "extraction_profile": "candidate_v2",
    })


class EconomicSymmetryTests(unittest.TestCase):
    def test_a_bill_bt(self):
        result = normalize_bill_for_comparison(bill=verified_bill())
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["fixed_sales_eur"], Decimal("30"))
        self.assertEqual(result["commercial_gross_eur_kwh"], Decimal("0.228"))
        self.assertEqual(result["commercial_net_eur_kwh"], Decimal("0.228") / Decimal("1.10"))

    def test_b_equivalent_cte_has_zero_saving(self):
        bill = verified_bill()
        offer = {"id": "equivalent", "fields": {
            "id_offerta": "equivalent", "Tipo tariffa": "Fisso",
            "Prezzo fisso €/kWh": 0.228 / 1.10, "Costo fisso mensile": 15,
            "Index coefficient": 1, "Loss coefficient": 1.10,
            "Additional unit cost": 0, "Economic details": candidate_details().model_dump(mode="json"),
        }}
        with patch.dict(os.environ, {"NET_BILLY_CTE_EXTRACTION_PROFILE": "candidate_v2"}), \
             patch.object(confronto, "get_offerte", return_value=[offer]), \
             patch.object(confronto, "get_prezzo_mercato", return_value={"prezzo_medio": 0.120}):
            result = confronto.confronta_offerte(bill)[0]
        self.assertEqual(result["totale_periodo_simulato"], 150)
        self.assertEqual(result["risparmio_periodo"], 0)

    def test_extracted_variable_sales_and_separate_fixed_fee_are_symmetric(self):
        bill = verified_bill(sales=120, fixed=30)
        bill["economic_scope"]["sales_includes_fixed"] = False
        result = normalize_bill_for_comparison(bill=bill)
        self.assertEqual(result["commercial_gross_eur_kwh"], Decimal("0.228"))
        self.assertEqual(result["comparable_sales_excluding_fixed_eur"], Decimal("120"))
        self.assertEqual(result["comparable_current_cost_eur"], Decimal("150"))

    def test_real_extraction_path_generates_scope_before_comparison(self):
        provider_result = ScaleDownEntities([
            {"type": "kwh_totali", "text": "500"},
            {"type": "mesi_bolletta", "text": "2"},
            {"type": "spesa_vendita_energia", "text": "120 EUR"},
            {"type": "quota_fissa_vendita", "text": "15 EUR"},
            {"type": "periodicita_quota_fissa", "text": "Mensile"},
            {"type": "tipo_fornitura", "text": "Energia elettrica"},
            {"type": "tipologia_cliente", "text": "Domestico"},
        ], 1)
        with patch.object(bolletta_extraction, "extract_pdf", return_value=provider_result):
            bill = bolletta_extraction.extract_bolletta(b"%PDF-original")
        bill["data_riferimento"] = "2026-12-10"
        offer = {"id": "equivalent", "fields": {
            "id_offerta": "equivalent", "Tipo tariffa": "Fisso",
            "Prezzo fisso \N{EURO SIGN}/kWh": 0.228 / 1.10, "Costo fisso mensile": 15,
            "Index coefficient": 1, "Loss coefficient": 1.10,
            "Additional unit cost": 0, "Economic details": candidate_details().model_dump(mode="json"),
        }}
        with patch.dict(os.environ, {"NET_BILLY_CTE_EXTRACTION_PROFILE": "candidate_v2"}), \
             patch.object(confronto, "get_offerte", return_value=[offer]), \
             patch.object(confronto, "get_prezzo_mercato", return_value={"prezzo_medio": 0.120}):
            result = confronto.confronta_offerte(bill)[0]
        self.assertEqual(bill["economic_scope"]["status"], "verified")
        self.assertEqual(result["bill_normalization_status"], "conventional_calculable")
        self.assertEqual(result["risparmio_periodo"], 0)

    def test_c_and_e_fixed_price_and_fee(self):
        for fixed_fee, expected_cost, expected_saving in ((15, 129.5, 20.5), (10, 119.5, 30.5)):
            bill = verified_bill()
            offer = {"id": "cheaper", "fields": {
                "id_offerta": "cheaper", "Tipo tariffa": "Fisso",
                "Prezzo fisso €/kWh": 0.170, "Costo fisso mensile": fixed_fee,
                "Index coefficient": 1, "Loss coefficient": 1.10,
                "Additional unit cost": 0, "Economic details": candidate_details().model_dump(mode="json"),
            }}
            with patch.dict(os.environ, {"NET_BILLY_CTE_EXTRACTION_PROFILE": "candidate_v2"}), \
                 patch.object(confronto, "get_offerte", return_value=[offer]):
                result = confronto.confronta_offerte(bill)[0]
            self.assertEqual(result["totale_periodo_simulato"], expected_cost)
            self.assertEqual(result["risparmio_periodo"], expected_saving)

    def test_d_gross_input_normalizes_to_same_net_price(self):
        result = conventional_cte_unit_price(commercial_gross_eur_kwh="0.187", loss_coefficient="1.10")
        self.assertEqual(result["commercial_net_eur_kwh"], Decimal("0.17"))

    def test_f_imbalance_formula_is_single_application(self):
        result = conventional_cte_unit_price(
            commercial_gross_eur_kwh="0.187", imbalance_unit_eur_kwh=Decimal("0.00132"),
            loss_coefficient="1.10")
        self.assertEqual(result["unit_price_conventional_eur_kwh"], Decimal("0.20032"))

    def test_g_variable_pun_plus_spread(self):
        details = candidate_details(tariff="Variabile")
        result = compose_unit_price(
            supply_type="Luce", tariff_type="Variabile", market_price="0.12",
            spread="0.02", index_coefficient="1.10", loss_coefficient="1.10",
            additional_unit_cost="0", economic_details=details,
            centralized_charge="0.012")
        self.assertEqual(result, Decimal("0.164"))

    def test_h_gas_has_neutral_loss(self):
        result = compose_unit_price(
            supply_type="Gas", tariff_type="Fisso", fixed_price="0.59",
            loss_coefficient="1", additional_unit_cost="0",
            economic_details=EconomicDetails.model_validate({"dispatch": {"mode": "not_applicable"}}))
        self.assertEqual(result, Decimal("0.59"))

    def test_i_excluded_components_are_not_subtracted_twice(self):
        excluded = {"imbalance": False, "dispatch": False, "capacity": False, "additional": False}
        result = normalize_bill_for_comparison(bill=verified_bill(included=excluded))
        self.assertEqual(result["comparable_sales_variable_eur"], Decimal("156"))

    def test_j_documentary_regulated_difference_is_visible(self):
        result = conventional_cte_unit_price(
            commercial_gross_eur_kwh="0.187", documentary_dispatch_eur_kwh=None,
            documentary_capacity_eur_kwh=None)
        self.assertEqual(result["dispatch_source"], "conventional")
        self.assertEqual(result["capacity_source"], "conventional")

    def test_unknown_bill_perimeter_requires_manual_review(self):
        self.assertEqual(normalize_bill_for_comparison(bill={"tipo_fornitura": "Luce"})["status"], "manual_review")


if __name__ == "__main__":
    unittest.main()
