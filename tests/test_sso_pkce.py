import base64
import hashlib
import os
import threading
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import FastAPI
from fastapi import HTTPException
from fastapi.testclient import TestClient

import auth_endpoint
import sso_service


VERIFIER = "a" * 43
CHALLENGE = base64.urlsafe_b64encode(
    hashlib.sha256(VERIFIER.encode("ascii")).digest()
).rstrip(b"=").decode("ascii")
REDIRECT_URI = "https://crm.example.test/auth/core/callback"
ENVIRONMENT = {
    "CORE_SSO_CRM_CLIENT_SECRET": "synthetic-client-secret",
    "CORE_SSO_CRM_REDIRECT_URIS": REDIRECT_URI,
    "CORE_SSO_CODE_TTL_SECONDS": "90",
}
AUTHORIZATION = "Basic " + base64.b64encode(
    b"net-billy-crm:synthetic-client-secret"
).decode("ascii")


class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.session_valid = True
        self.user_active = True
        self.codes = {}


class Cursor:
    def __init__(self, store):
        self.store = store
        self.result = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, statement, params):
        if statement.lstrip().startswith("INSERT INTO crm_authorization_codes"):
            code_hash, client_id, redirect_uri, challenge, state, expires_at, _, _ = params
            with self.store.lock:
                if not self.store.session_valid or not self.store.user_active:
                    self.result = None
                    return
                self.store.codes[code_hash] = {
                    "client_id": client_id, "redirect_uri": redirect_uri,
                    "challenge": challenge, "state": state, "expires_at": expires_at,
                    "consumed": False,
                }
                self.result = {"id": "code-row"}
            return
        code_hash, client_id, redirect_uri, challenge, _ = params
        with self.store.lock:
            record = self.store.codes.get(code_hash)
            valid = bool(
                record and not record["consumed"] and
                record["expires_at"] > datetime.now(timezone.utc) and
                record["client_id"] == client_id and
                record["redirect_uri"] == redirect_uri and
                record["challenge"] == challenge and
                self.store.session_valid and self.store.user_active
            )
            if valid:
                record["consumed"] = True
                self.result = {
                    "user_id": "user-a", "tenant_id": "tenant-a", "role": "operator",
                }
            else:
                self.result = None

    def fetchone(self):
        return self.result


class Connection:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def cursor(self):
        return Cursor(self.store)


class SsoPkceTests(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.environment = patch.dict(os.environ, ENVIRONMENT, clear=False)
        self.connection = patch.object(
            sso_service, "_connection", side_effect=lambda: Connection(self.store)
        )
        self.environment.start()
        self.connection.start()
        self.addCleanup(self.environment.stop)
        self.addCleanup(self.connection.stop)

    def issue(self):
        return sso_service.issue_crm_code(
            session_token="valid-core-session", redirect_uri=REDIRECT_URI,
            state="opaque-state", code_challenge=CHALLENGE,
            code_challenge_method="S256",
        )

    def exchange(self, code, verifier=VERIFIER, redirect_uri=REDIRECT_URI):
        return sso_service.exchange_crm_code(
            authorization=AUTHORIZATION, code=code,
            code_verifier=verifier, redirect_uri=redirect_uri,
        )

    def test_valid_flow_returns_only_authenticated_identity(self):
        code = self.issue()
        self.assertNotIn(code, self.store.codes)
        self.assertEqual(self.exchange(code), {
            "user_id": "user-a", "tenant_id": "tenant-a", "role": "operator",
        })

    def test_expired_code_is_rejected(self):
        code = self.issue()
        self.store.codes[sso_service._digest(code)]["expires_at"] = (
            datetime.now(timezone.utc) - timedelta(seconds=1)
        )
        with self.assertRaises(HTTPException) as caught:
            self.exchange(code)
        self.assertEqual(caught.exception.status_code, 400)

    def test_code_is_single_use(self):
        code = self.issue()
        self.exchange(code)
        with self.assertRaises(HTTPException) as caught:
            self.exchange(code)
        self.assertEqual(caught.exception.status_code, 400)

    def test_wrong_verifier_is_rejected_without_consuming_code(self):
        code = self.issue()
        with self.assertRaises(HTTPException):
            self.exchange(code, verifier="b" * 43)
        self.assertEqual(self.exchange(code)["user_id"], "user-a")

    def test_unallowlisted_redirect_is_rejected_exactly(self):
        with self.assertRaises(HTTPException) as caught:
            sso_service.issue_crm_code(
                session_token="valid-core-session", redirect_uri=REDIRECT_URI + "/extra",
                state="opaque-state", code_challenge=CHALLENGE,
                code_challenge_method="S256",
            )
        self.assertEqual(caught.exception.status_code, 400)

    def test_invalid_session_or_inactive_user_cannot_issue_code(self):
        for attribute in ("session_valid", "user_active"):
            with self.subTest(attribute=attribute):
                setattr(self.store, attribute, False)
                with self.assertRaises(HTTPException) as caught:
                    self.issue()
                self.assertEqual(caught.exception.status_code, 401)
                setattr(self.store, attribute, True)

    def test_exchange_requires_authenticated_crm_backend(self):
        code = self.issue()
        with self.assertRaises(HTTPException) as caught:
            sso_service.exchange_crm_code(
                authorization=None, code=code, code_verifier=VERIFIER,
                redirect_uri=REDIRECT_URI,
            )
        self.assertEqual(caught.exception.status_code, 401)

    def test_pkce_s256_is_mandatory(self):
        with self.assertRaises(HTTPException) as caught:
            sso_service.issue_crm_code(
                session_token="valid-core-session", redirect_uri=REDIRECT_URI,
                state="opaque-state", code_challenge=CHALLENGE,
                code_challenge_method="plain",
            )
        self.assertEqual(caught.exception.status_code, 400)

    def test_concurrent_reuse_has_exactly_one_winner(self):
        code = self.issue()
        barrier = threading.Barrier(3)
        outcomes = []

        def attempt():
            barrier.wait()
            try:
                self.exchange(code)
                outcomes.append("success")
            except HTTPException:
                outcomes.append("rejected")

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join()
        self.assertCountEqual(outcomes, ["success", "rejected"])

    def test_http_contract_preserves_state_and_forwards_client_authentication(self):
        app = FastAPI()
        app.include_router(auth_endpoint.router)
        client = TestClient(app)
        client.cookies.set("net_billy_session", "valid-core-session")
        with patch.object(auth_endpoint, "issue_crm_code", return_value="temporary-code") as issue:
            authorized = client.post(
                "/auth/authorize-crm",
                json={"redirect_uri": REDIRECT_URI, "state": "opaque-state",
                      "code_challenge": CHALLENGE, "code_challenge_method": "S256"},
            )
        self.assertEqual(authorized.status_code, 200)
        self.assertEqual(authorized.json(), {
            "code": "temporary-code", "state": "opaque-state", "redirect_uri": REDIRECT_URI,
        })
        self.assertEqual(issue.call_args.kwargs["session_token"], "valid-core-session")

        identity = {"user_id": "user-a", "tenant_id": "tenant-a", "role": "agent"}
        with patch.object(auth_endpoint, "exchange_crm_code", return_value=identity) as exchange:
            exchanged = client.post(
                "/auth/token", headers={"Authorization": AUTHORIZATION},
                json={"code": "temporary-code", "code_verifier": VERIFIER,
                      "redirect_uri": REDIRECT_URI},
            )
        self.assertEqual(exchanged.status_code, 200)
        self.assertEqual(exchanged.json(), identity)
        self.assertEqual(exchange.call_args.kwargs["authorization"], AUTHORIZATION)


if __name__ == "__main__":
    unittest.main()
