import base64
import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import crm_internal_endpoint


TENANT_A = "11111111-1111-4111-8111-111111111111"
TENANT_B = "22222222-2222-4222-8222-222222222222"
OPERATOR_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CLIENT_SECRET = "synthetic-client-secret"
AUTHORIZATION = "Basic " + base64.b64encode(
    f"net-billy-crm:{CLIENT_SECRET}".encode("ascii")
).decode("ascii")


class Cursor:
    def __init__(self, rows):
        self.rows = rows
        self.result = None
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, statement, params):
        self.executed.append((statement, params))
        operator_id, tenant_id = map(str, params)
        row = self.rows.get(operator_id)
        self.result = row if row and row["tenant_id"] == tenant_id else None

    def fetchone(self):
        return self.result


class Connection:
    def __init__(self, cursor):
        self.cursor_instance = cursor

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return self.cursor_instance


class CrmInternalOperatorTests(unittest.TestCase):
    def setUp(self):
        self.rows = {
            OPERATOR_ID: {
                "id": OPERATOR_ID, "tenant_id": TENANT_A,
                "role": "operator", "is_active": True,
            },
        }
        self.cursor = Cursor(self.rows)
        self.connection = patch.object(
            crm_internal_endpoint, "_connection",
            return_value=Connection(self.cursor),
        )
        self.environment = patch.dict(
            os.environ, {"CORE_SSO_CRM_CLIENT_SECRET": CLIENT_SECRET}, clear=False,
        )
        self.connection.start()
        self.environment.start()
        self.addCleanup(self.connection.stop)
        self.addCleanup(self.environment.stop)
        app = FastAPI()
        app.include_router(crm_internal_endpoint.router)
        self.client = TestClient(app)

    def get(self, operator_id=OPERATOR_ID, tenant_id=TENANT_A, authorization=AUTHORIZATION):
        return self.client.get(
            f"/internal/crm/v1/operators/{operator_id}",
            params={"tenant_id": tenant_id},
            headers={"Authorization": authorization},
        )

    def test_authenticated_request_returns_only_identity_contract(self):
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), self.rows[OPERATOR_ID])
        sql, params = self.cursor.executed[-1]
        self.assertIn("WHERE id = %s AND tenant_id = %s", sql)
        self.assertEqual(tuple(map(str, params)), (OPERATOR_ID, TENANT_A))

    def test_wrong_crm_credentials_are_rejected_before_database_access(self):
        wrong = "Basic " + base64.b64encode(b"net-billy-crm:wrong-secret").decode("ascii")
        response = self.get(authorization=wrong)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.cursor.executed, [])

    def test_missing_operator_returns_404(self):
        response = self.get(operator_id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
        self.assertEqual(response.status_code, 404)

    def test_operator_from_another_tenant_returns_404(self):
        response = self.get(tenant_id=TENANT_B)
        self.assertEqual(response.status_code, 404)

    def test_inactive_operator_is_returned_as_inactive(self):
        self.rows[OPERATOR_ID]["is_active"] = False
        response = self.get()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["is_active"])

    def test_all_supported_roles_are_returned_unchanged(self):
        for role in ("tenant_admin", "operator", "agent"):
            with self.subTest(role=role):
                self.rows[OPERATOR_ID]["role"] = role
                response = self.get()
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["role"], role)


if __name__ == "__main__":
    unittest.main()
