import base64
import io
import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import crm_internal_endpoint
from scaledown_provider import ScaleDownEntities


CLIENT_SECRET = "synthetic-client-secret"
AUTHORIZATION = "Basic " + base64.b64encode(
    f"net-billy-crm:{CLIENT_SECRET}".encode("ascii")
).decode("ascii")
PDF = b"%PDF-1.7 synthetic-anonymized-bill"


class CrmInternalBillExtractionTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(
            os.environ, {"CORE_SSO_CRM_CLIENT_SECRET": CLIENT_SECRET}, clear=False,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        app = FastAPI()
        app.include_router(crm_internal_endpoint.router)
        self.client = TestClient(app)

    def post(self, authorization=AUTHORIZATION, content=PDF, filename="bill.pdf"):
        return self.client.post(
            "/internal/crm/v1/bills/extract",
            headers={"Authorization": authorization},
            files={"file": (filename, content, "application/pdf")},
        )

    def test_authenticated_request_reuses_extractor_without_comparison_or_quota(self):
        extracted = {
            "cliente": "Cliente Sintetico", "codice_fiscale": "SYNTHETIC-CF",
            "partita_iva": None, "pod": "IT001E00000000", "tipo_fornitura": "Luce",
            "indirizzo": "Via Test 1", "comune": "Comune Test", "consumo_annuo": 2400.0,
            "potenza_kw": 3.0, "fornitore": "Fornitore Test",
            "tipologia_cliente": "Residenziale",
        }
        with patch.object(crm_internal_endpoint, "extract_bolletta", return_value=extracted) as extract:
            response = self.post()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {
            "holder_name": "Cliente Sintetico", "fiscal_code": "SYNTHETIC-CF",
            "vat_number": None, "supply_code": "IT001E00000000", "supply_type": "luce",
            "address": "Via Test 1", "city": "Comune Test", "annual_consumption": 2400.0,
            "power_kw": 3.0, "supplier": "Fornitore Test", "customer_type": "domestico",
        })
        extract.assert_called_once_with(PDF)
        self.assertNotIn("comparison_slot", crm_internal_endpoint.__dict__)
        self.assertNotIn("confronta_offerte", crm_internal_endpoint.__dict__)

    def test_missing_values_are_null_and_not_invented(self):
        with patch.object(crm_internal_endpoint, "extract_bolletta", return_value={}):
            response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(all(value is None for value in response.json().values()))

    def test_existing_pipeline_normalizes_additional_crm_fields(self):
        entities = ScaleDownEntities([
            {"type": field, "text": value}
            for field, value in {
                "cliente": "Azienda Sintetica SRL", "codice_fiscale": "SYNTHETIC-CF",
                "partita_iva": "SYNTHETIC-VAT", "indirizzo": "Via Test 1",
                "comune": "Comune Test", "pod": "IT001E00000000", "consumo_annuo": "2.400 kWh",
                "kwh_totali": "200 kWh", "mesi_bolletta": "1",
                "spesa_vendita_energia": "40 EUR", "quota_fissa_vendita": "10 EUR",
                "periodicita_quota_fissa": "Mensile", "tipo_fornitura": "Energia elettrica",
                "tipologia_cliente": "Altri Usi", "potenza_kw": "6 kW",
                "fornitore": "Fornitore Test",
            }.items()
        ], 10)
        with patch("bolletta_extraction.extract_pdf", return_value=entities):
            response = self.post()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["annual_consumption"], 2400.0)
        self.assertEqual(response.json()["customer_type"], "business")
        self.assertEqual(response.json()["supplier"], "Fornitore Test")

    def test_wrong_credentials_are_rejected_before_reading_or_extraction(self):
        wrong = "Basic " + base64.b64encode(b"net-billy-crm:wrong").decode("ascii")
        with patch.object(crm_internal_endpoint, "prepare_bill_pdf") as prepare, patch.object(
            crm_internal_endpoint, "extract_bolletta"
        ) as extract:
            response = self.post(authorization=wrong)
        self.assertEqual(response.status_code, 401)
        prepare.assert_not_called()
        extract.assert_not_called()

    def test_jpeg_is_converted_by_existing_document_pipeline(self):
        generated = b"%PDF-generated"
        with patch.object(crm_internal_endpoint, "prepare_bill_pdf", return_value=generated) as prepare, patch.object(
            crm_internal_endpoint, "extract_bolletta", return_value={}
        ) as extract:
            response = self.post(content=b"synthetic-jpeg", filename="bill.jpg")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(prepare.call_args.args[0])
        self.assertEqual(len(prepare.call_args.args[1]), 1)
        extract.assert_called_once_with(generated)

    def test_unsupported_format_is_rejected_without_extraction(self):
        with patch.object(crm_internal_endpoint, "extract_bolletta") as extract:
            response = self.post(filename="bill.txt", content=b"synthetic")
        self.assertEqual(response.status_code, 415)
        extract.assert_not_called()


if __name__ == "__main__":
    unittest.main()
