import os
import secrets
import tempfile
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

# Prevent the background price feed from starting during tests.
# app.py calls startup() at import time which would otherwise spawn a
# thread that downloads from Yahoo Finance on a schedule.
with patch("price_feed.feed.start"), patch.dict(os.environ, DO701_AI_CHECK="0"):
    from app import app

from control import initialize, ROUTE, PLANS


class Control(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        key = secrets.token_urlsafe(32)
        config = patch.dict(os.environ,
                            MX16_STATE_DIR=directory.name,
                            MX16_ADMIN_KEY=key,
                            MX16_SESSION_SECRET=secrets.token_urlsafe(32))
        config.start()
        self.addCleanup(config.stop)
        initialize()
        self.client = app.test_client()
        self.headers = {"Authorization": "Bearer " + key}
        self.initial = self.client.get(ROUTE).json
        self.data = dict(plan=PLANS[1], revision=self.initial['revision'], paused=False, hours=24)

    def send(self, **changes):
        return self.client.post(ROUTE, headers=self.headers, json=dict(self.data, **changes))

    def test_ui_and_default(self):
        self.assertTrue(self.initial["paused"])
        self.assertTrue(self.initial["configured"])
        for path in ("/admin", "/panel.js", "/panel.css"):
            with self.client.get(path) as r:
                self.assertEqual(r.status_code, 200)
                self.assertNotIn(os.environ['MX16_ADMIN_KEY'].encode(), r.data)
                self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        self.assertEqual(self.client.get(ROUTE).headers["Access-Control-Allow-Origin"], "*")
        self.assertNotIn("Access-Control-Allow-Origin", self.client.options(ROUTE).headers)

    def test_authority(self):
        self.assertEqual(self.client.post(ROUTE, json=self.data).status_code, 401)
        self.assertEqual(self.client.post(ROUTE, json=self.data,
                                          headers=dict(self.headers,
                                                       Origin="https://invalid.example")).status_code, 403)
        with patch.dict(os.environ, MX16_ADMIN_KEY=""):
            self.assertEqual(self.send().status_code, 503)
        self.assertEqual(self.initial['revision'], self.client.get(ROUTE).json["revision"])

    def test_exact_fields(self):
        for change in (dict(hours=True), dict(hours=5), dict(hours=24.0),
                       dict(plan="other"), dict(paused="false"), dict(auto=True),
                       dict(account="demo"), dict(plan={})):
            self.assertEqual(self.send(**change).status_code, 400)

    def test_four_plans_and_pause(self):
        for plan in PLANS:
            result = self.send(plan=plan).json
            self.assertFalse(result['paused'])
            self.assertEqual(result['plan'], plan)
            self.assertFalse(result['cloudExecution'])
            self.assertEqual(result['expiresAt'] - result['updatedAt'], 86400000)
            self.assertEqual(self.send().status_code, 409)
            self.data['revision'] = result['revision']
        self.assertTrue(self.send(paused=True).json['paused'])

    def test_continuous_selection_is_stoppable(self):
        state = self.send(hours=0).json
        self.assertEqual(state["expiresAt"], -1)
        with patch("control.now_ms", return_value=state["updatedAt"] + 7 * 86400000):
            self.assertFalse(self.client.get(ROUTE).json["paused"])
            self.assertTrue(self.send(revision=state["revision"], paused=True).json["paused"])

    def test_restart_and_expiry(self):
        result = self.send(hours=1).json
        initialize()
        self.assertEqual(result['revision'], self.client.get(ROUTE).json['revision'])
        with patch('control.now_ms', return_value=result['expiresAt']):
            self.assertTrue(self.client.get(ROUTE).json['paused'])
        with patch.dict(os.environ, MX16_ADMIN_KEY=""):
            self.assertTrue(self.client.get(ROUTE).json['paused'])

    def test_atomic_compare_and_set(self):
        def submit(_):
            return app.test_client().post(ROUTE, json=self.data,
                                          headers=self.headers).status_code
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sorted(pool.map(submit, range(4))), [200, 409, 409, 409])


if __name__ == '__main__':
    unittest.main()
