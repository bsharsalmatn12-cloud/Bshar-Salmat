"""Contract checks for the public health monitor + price hub."""
import os
import secrets
import unittest
import sqlite3
from unittest.mock import patch

# Prevent price_feed from starting its background thread on import
# (would otherwise hit Yahoo Finance during tests).
with patch("price_feed.feed.start"), patch.dict(os.environ, DO701_AI_CHECK="0"):
    from app import app


class HealthContract(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_public_health_has_no_trading_state(self):
        for path in ("/", "/health", "/status"):
            response = self.client.get(path, headers={"Origin": "https://quotex.com"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Access-Control-Allow-Origin"], "*")
            self.assertFalse(response.json["cloudExecution"])
            self.assertNotIn("token", str(response.json).lower())
            self.assertNotIn("amount", response.json)
        status = self.client.get("/status").json
        self.assertFalse(status["sessionConnected"])
        self.assertEqual(status["priceFeed"], "yahoo")

    def test_legacy_ack_does_not_save_or_expose_account(self):
        valid = {"accountType": "demo", "amount": 5, "scope": "preferences-only"}
        response = self.client.post("/sync-session", json=valid)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["sessionConnected"])
        status = self.client.get("/status").json
        self.assertNotIn("accountType", status)
        self.assertNotIn("amount", status)

    def test_rejects_credentials_and_invalid_numbers(self):
        valid = {"accountType": "demo", "amount": 5, "scope": "preferences-only"}
        for body in (
            dict(valid, token="secret"),
            dict(valid, amount="nan"),
            dict(valid, amount="inf"),
            dict(valid, amount=True),
            dict(valid, amount=10**400),
            dict(valid, amount=-1),
            {"accountType": "demo", "scope": "preferences-only"},
        ):
            with self.subTest(body=body):
                self.assertEqual(
                    self.client.post("/sync-session", json=body).status_code, 400
                )

    def test_health_is_fresh_and_separate_from_prices(self):
        response = self.client.get("/health")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertTrue(response.json["ok"])
        self.assertEqual(response.json["priceFeed"], "yahoo")
        self.assertFalse(response.json["sessionConnected"])
        self.assertTrue(response.json["serverTime"].endswith("Z"))

    def test_unavailable_state_never_returns_healthy(self):
        for exc in [sqlite3.OperationalError(), OSError(), TypeError()]:
            with patch("app.database", side_effect=exc):
                response = self.client.get("/health")
                self.assertEqual(response.status_code, 503)
                self.assertFalse(response.json["controlReady"])
                self.assertFalse(response.json["ok"])
        self.assertTrue(self.client.get("/health").json["ok"])

    def test_no_key_disables_remote_control_only(self):
        with patch.dict("os.environ", MX16_ADMIN_KEY=""):
            data = self.client.get("/health").json
            self.assertFalse(data["controlReady"])
            self.assertTrue(data["controlPaused"])
            self.assertFalse(data["cloudExecution"])
            self.assertTrue(data["online"])

    def test_request_limits_and_legacy_preflight(self):
        self.assertEqual(self.client.options("/sync-session").status_code, 204)
        self.assertEqual(
            self.client.post("/sync-session", json={"body": "x" * 9000}).status_code,
            413,
        )
        self.assertEqual(
            self.client.post(
                "/sync-session", data="[" * 1600, content_type="application/json"
            ).status_code,
            400,
        )

    def test_no_signal_or_state_change_endpoints(self):
        self.assertEqual(self.client.get("/api/signal").json["decision"], "WAIT")
        self.assertEqual(
            self.client.post("/api/settings", json={"autoTrading": True}).status_code,
            404,
        )
        self.assertEqual(
            self.client.post("/api/telemetry", json={"pingMs": 2}).status_code,
            404,
        )

    def test_symbols_endpoint(self):
        response = self.client.get("/api/symbols")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["ok"])
        self.assertIsInstance(response.json["symbols"], list)

    def test_session_endpoint(self):
        # Missing secret → 503
        with patch.dict(os.environ, MX16_SESSION_SECRET=""):
            r = self.client.post("/api/session", json={"device": "test"})
            self.assertEqual(r.status_code, 503)

        # Valid secret + valid device → 200 with token
        secret = secrets.token_urlsafe(40)
        with patch.dict(os.environ, MX16_SESSION_SECRET=secret):
            r = self.client.post("/api/session", json={"device": "test-1"})
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.json["ok"])
            self.assertIn("token", r.json)
            self.assertEqual(r.json["ttlSec"], 86400)

            # Missing device → 400
            r = self.client.post("/api/session", json={})
            self.assertEqual(r.status_code, 400)

            # Invalid device type → 400
            r = self.client.post("/api/session", json={"device": 123})
            self.assertEqual(r.status_code, 400)

            # Empty device string → 400
            r = self.client.post("/api/session", json={"device": ""})
            self.assertEqual(r.status_code, 400)

            # Too long device → 400
            r = self.client.post("/api/session", json={"device": "x" * 200})
            self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
