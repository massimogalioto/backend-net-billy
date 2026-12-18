import unittest
from contextlib import contextmanager
from unittest.mock import patch

from fastapi import HTTPException

import auth_service
import main


class FakeCursor:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, statement, params=None):
        self.executed.append((statement, params))

    def fetchone(self):
        return next(self.rows)


class FakeConnection:
    def __init__(self, rows):
        self.cursor_instance = FakeCursor(rows)

    def cursor(self):
        return self.cursor_instance


class CoreRoleTests(unittest.TestCase):
    def test_all_application_roles_are_valid_and_unknown_is_rejected(self):
        for role in ("tenant_admin", "operator", "agent"):
            self.assertEqual(auth_service._validated_role(role), role)
        with self.assertRaises(HTTPException) as caught:
            auth_service._validated_role("manager")
        self.assertEqual(caught.exception.status_code, 401)

    def test_register_creates_first_user_as_tenant_admin_and_preserves_free_plan(self):
        connection = FakeConnection([
            None,
            {"id": "plan-free", "code": "FREE", "name": "Free"},
            {"id": "tenant-new", "company_name": "Nuova attività"},
            {
                "id": "user-new", "email": "new@example.com", "first_name": "Mario",
                "last_name": "Rossi", "tenant_id": "tenant-new", "role": "tenant_admin",
            },
        ])

        @contextmanager
        def fake_connection():
            yield connection

        with patch.object(auth_service, "_connection", fake_connection), \
             patch.object(auth_service, "hash_password", return_value="synthetic-hash"), \
             patch.object(auth_service, "create_session", return_value="synthetic-session"):
            user, token = auth_service.register(
                company_name="Nuova attività", name="Mario Rossi",
                email="new@example.com", password="synthetic-password",
            )

        self.assertEqual(user.role, "tenant_admin")
        self.assertEqual(user.plan_code, "FREE")
        self.assertEqual(token, "synthetic-session")
        statements = "\n".join(item[0] for item in connection.cursor_instance.executed)
        self.assertIn("'tenant_admin'", statements)
        self.assertNotIn("VALUES (%s, %s, %s, %s, %s, 'operator'", statements)

    def test_operator_and_agent_identities_keep_tenant_and_plan(self):
        base = {
            "id": "user", "email": "user@example.com", "first_name": "Test",
            "last_name": "User", "tenant_id": "tenant", "company_name": "Tenant",
            "plan_code": "START", "plan_name": "Start",
        }
        for role in ("operator", "agent", "tenant_admin"):
            user = auth_service._row_to_user({**base, "role": role})
            self.assertEqual(user.role, role)
            self.assertEqual(user.tenant_id, "tenant")
            self.assertEqual(user.plan_code, "START")

    def test_comparator_accepts_all_three_roles_and_keeps_tenant_limits(self):
        class Slot:
            def __init__(self):
                self.recorded = None

            def record_success(self, supply_type):
                self.recorded = supply_type

        calls = []

        @contextmanager
        def fake_slot(tenant_id, user_id):
            slot = Slot()
            calls.append((tenant_id, user_id, slot))
            yield slot

        bill = main.BollettaInput(
            kwh_totali=1000,
            mesi_bolletta=12,
            spesa_materia_energia=200,
            spesa_vendita_energia=220,
            quota_fissa_vendita=10,
            tipo_fornitura="Luce",
            tipologia_cliente="Residenziale",
            data_riferimento="2026-12-18",
        )
        with patch.object(main, "comparison_slot", fake_slot), patch.object(
            main, "confronta_offerte", return_value=[{"id": "synthetic-offer"}]
        ):
            for role in ("tenant_admin", "operator", "agent"):
                user = auth_service.CurrentUser(
                    f"user-{role}", f"{role}@example.test", role,
                    "tenant-a", "Tenant A", "START", "Start", role,
                )
                result = main.confronta_bolletta(bill, user)
                self.assertEqual(result["offerte"], [{"id": "synthetic-offer"}])

        self.assertEqual([call[0] for call in calls], ["tenant-a"] * 3)
        self.assertEqual([call[2].recorded for call in calls], ["Luce"] * 3)


if __name__ == "__main__":
    unittest.main()
