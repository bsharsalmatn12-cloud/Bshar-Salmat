import json
import os
import secrets
import unittest
from unittest.mock import patch

with patch("price_feed.feed.start"), patch.dict(os.environ, DO701_AI_CHECK="0"):
    from app import app
import advisor


class AdvisorTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.prefix = advisor.PATH
        self.admin, self.provider = secrets.token_hex(24), secrets.token_hex(25)
        for ctx in (patch.dict(os.environ, MX16_ADMIN_KEY=self.admin, XPL_API_KEY=self.provider),
                    patch.object(advisor, "link", advisor.Link()),
                    patch("advisor.time.time", return_value=1800000012)):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.chart = {"bars": [[100, 101, 99, 100.1] for i in range(30)], "closedAt": 1800000000}
        self.admin_header = {"Authorization": "Bearer " + self.admin}

    def action(self, op="issue"):
        r = self.client.post(self.prefix + "/admin", headers=self.admin_header, json={"action": op})
        self.assertEqual(r.status_code, 200, r.json)
        return r.json

    def pair(self):
        code = self.action()["code"]
        resp = self.client.post(self.prefix + "/pair", json={"code": code})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json["ttl"], 86400)
        self.assertEqual(self.client.post(self.prefix+"/pair", json={"code":code}).status_code, 401)
        return {"Authorization": "Bearer " + resp.json["access"]}

    def test_admin_and_preflight(self):
        self.assertEqual(self.client.post(self.prefix+"/admin", json={"action":"issue"}).status_code,401)
        r = self.client.post(self.prefix+"/admin", json={"action":"issue"},
                             headers=dict(self.admin_header, Origin="https://outside.invalid"))
        self.assertEqual(r.status_code,403)
        self.assertNotIn("Access-Control-Allow-Origin",self.client.options(self.prefix+"/admin").headers)
        for route in ("/review","/pair","/link"):
            r = self.client.options(self.prefix+route)
            self.assertEqual(r.headers["Access-Control-Allow-Origin"],"*")
            self.assertIn("Authorization",r.headers["Access-Control-Allow-Headers"])
        for key in (self.admin,self.provider):
            self.assertNotIn(key.encode(), self.client.get("/health").data)

    def test_device_check_is_free_and_respects_revocation(self):
        phone = self.pair()
        path = self.prefix + "/link"
        with patch("advisor.request_model") as model:
            self.assertTrue(self.client.get("/health").json["ai"]["linkCheck"])
            self.assertEqual(self.client.post(path, json={}).status_code, 401)
            self.assertEqual(self.client.post(path, headers=phone, json={"bars":[]}).status_code, 400)
            reply = self.client.post(path, headers=phone, json={})
            self.assertEqual(reply.status_code, 200)
            self.assertLessEqual(reply.json["ttl"], 86400)
            self.assertGreater(reply.json["ttl"], 0)
            self.assertFalse(reply.json["cloudExecution"])
            self.action("revoke")
            self.assertEqual(self.client.post(path, headers=phone, json={}).status_code, 401)
            model.assert_not_called()

    def test_truncated_answer_cannot_approve(self):
        phone = self.pair()
        with patch("advisor.http.client.HTTPSConnection") as http:
            resp = http.return_value.getresponse.return_value
            resp.status = 200
            resp.read.return_value = json.dumps({"choices":[{"finish_reason":"length",
                "message":{"content":'{"trend":"UP","reason":"momentum"}'}}]}).encode()
            self.assertEqual(self.review(phone).json["error"], "format")
            self.assertEqual(self.review(phone).headers["Retry-After"], "60")

    def test_expired_and_rotated(self):
        code = self.action()["code"]
        advisor.link.until=0
        self.assertEqual(self.client.post(self.prefix+"/pair",json={"code":code}).status_code,401)
        first = self.pair()
        second = self.pair()
        self.assertEqual(self.review(first).status_code,401)
        self.action("revoke")
        self.assertEqual(self.review(second).status_code,401)
        third = self.pair()
        advisor.link.expiry=0
        self.assertEqual(self.review(third).status_code,401)

    def review(self, headers, **edits):
        return self.client.post(self.prefix+"/review", json=dict(self.chart, **edits), headers=headers)

    def test_exact_contract_and_age(self):
        h = self.pair()
        with patch("advisor.request_model") as upstream:
            for denied in (self.admin_header,{}):
                self.assertEqual(self.review(denied).status_code,401)
            for patchdata in (dict(symbol="EUR"),dict(account="demo"),dict(model="model"),
                              dict(prompt="outside"),dict(closedAt=True),dict(bars=[]),
                              dict(bars=[[100,102,101,101]]*30),dict(bars=[[100,True,97,100]]*30),
                              dict(bars=[[100,float("inf"),97,100]]*30)):
                self.assertEqual(self.review(h, **patchdata).status_code,400)
            self.assertEqual(self.review(h,closedAt=1799999940).status_code,409)
            upstream.assert_not_called()

    def test_provider_request_and_throttle(self):
        h = self.pair()
        with patch("advisor.http.client.HTTPSConnection") as https:
            conn = https.return_value
            resp = conn.getresponse.return_value
            resp.status=200
            resp.read.return_value=json.dumps({"choices":[{"message":{"content":
                '{"trend":"UP","reason":"momentum"}'}}]}).encode()
            result=self.review(h)
            self.assertEqual(result.json["trend"],"UP")
            self.assertFalse(result.json["cloudExecution"])
            self.assertEqual(self.review(h).status_code,429)
            conn.request.assert_called_once()
            method, path, payload, headers = conn.request.call_args.args
            self.assertEqual((method, path), ("POST","/v1/chat/completions"))
            self.assertEqual(https.call_args.args[0], "api.experientiallabs.ai")
            self.assertEqual(headers["Authorization"],"Bearer "+self.provider)
            self.assertEqual(json.loads(json.loads(payload)["messages"][1]["content"]), self.chart["bars"])
            self.assertNotIn(self.provider.encode(),result.data)
            self.assertNotIn(self.admin.encode(),payload)
            self.assertEqual(advisor.info()["status"],"verified")

    def test_timeout_denial_and_bad_json(self):
        with patch("advisor.http.client.HTTPSConnection") as https:
            res=https.return_value.getresponse.return_value
            for status, err in ((401,"provider_denied"),(403,"provider_denied"),(429,"quota"),
                                (302,"provider_error"),(400,"request_rejected"),(402,"plan_limit"),
                                (404,"model_unavailable"),(503,"provider_down"),(200,"format")):
                res.status=status
                res.read.return_value=b'{"choices":[{"message":{"content":"not a trend"}}]}'
                with self.assertRaisesRegex(advisor.ProviderFailure,err):
                    advisor.request_model(None)
            res.read.side_effect=TimeoutError()
            with self.assertRaisesRegex(advisor.ProviderFailure,"timeout"):
                advisor.request_model(None)

    def test_deny_late_and_revoked(self):
        h=self.pair()
        with patch("advisor.request_model",return_value={"trend":"WAIT","reason":"flat"}), \
             patch("advisor.time.time",side_effect=[1800000055,1800000061,1800000061]):
            self.assertEqual(self.review(h).status_code,409)
        advisor.link.calls.clear()
        def invalidate(_):
            advisor.link.revoke()
            return {"trend":"UP","reason":"breakout"}
        with patch("advisor.request_model",side_effect=invalidate):
            self.assertEqual(self.review(h).status_code,401)

    def test_missing_key_and_test_action(self):
        with patch.dict(os.environ,XPL_API_KEY=""):
            data=self.client.get("/health").json
            self.assertFalse(data["ai"]["configured"])
            self.assertTrue(data["ok"])
            self.assertEqual(self.review({}).status_code,503)
        with patch("advisor.request_model",return_value={"trend":"WAIT","reason":"mixed"}) as model:
            self.assertTrue(self.action("test")["ok"])
            model.assert_called_once_with(None)

    def test_echo_compatible(self):
        with patch("advisor.request_model") as upstream:
            self.assertEqual(self.client.post("/api/tunnel",json={"test":3}).json["echo"],{"test":3})
            upstream.assert_not_called()

    def test_boot_without_host_metadata_is_once_and_can_be_disabled(self):
        with patch.dict(os.environ, RENDER_SERVICE_ID="", DO701_AI_CHECK="0"), \
             patch("advisor.request_model",return_value={"trend":"WAIT","reason":"mixed"}) as model:
            self.assertIsNone(advisor.check_on_boot())
            model.assert_not_called()
            os.environ["DO701_AI_CHECK"] = "1"
            worker = advisor.check_on_boot()
            worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertIsNone(advisor.check_on_boot())
            model.assert_called_once_with(None)
            self.assertEqual(advisor.info()["status"], "verified")

    def test_boot_reports_denial_without_publishing_provider_text(self):
        with patch.dict(os.environ, DO701_AI_CHECK="1"), \
             patch("advisor.request_model",side_effect=advisor.ProviderFailure("provider_denied")):
            advisor.check_on_boot().join(2)
            self.assertEqual(advisor.info()["status"],"provider_denied")
            self.assertNotIn(self.provider, str(advisor.info()))

    def test_worker_launches_once_after_preload(self):
        with patch("app._worker_pid", None), patch("advisor.check_on_boot") as check:
            self.client.get("/health")
            self.client.get("/health")
            check.assert_called_once_with()
            with patch("app.os.getpid",return_value=497):
                self.client.get("/status")
                self.assertEqual(check.call_count,2)

    def test_no_automatic_call_by_default_and_402_is_private(self):
        os.environ.pop("DO701_AI_CHECK", None)
        with patch("advisor.http.client.HTTPSConnection") as conn:
            self.assertIsNone(advisor.check_on_boot())
            self.client.get("/health")
            conn.assert_not_called()
            phone = self.pair()
            reply = conn.return_value.getresponse.return_value
            reply.status = 402
            reply.read.return_value = json.dumps({"error":{"code":"card_required","message":self.provider}}).encode()
            r = self.client.post(self.prefix+"/admin", headers=self.admin_header, json={"action":"test"})
            self.assertEqual(r.status_code,402)
            self.assertEqual(r.json["detail"],"card_required")
            self.assertNotIn(self.provider.encode(),r.data)
            self.assertNotIn("Access-Control-Allow-Origin",r.headers)
            health = self.client.get("/health")
            self.assertEqual(health.json["ai"]["status"], "plan_limit")
            self.assertNotIn(b"card_required",health.data)
            advisor.link.calls.clear()
            denied = self.review(phone)
            self.assertEqual(denied.status_code, 402)
            self.assertEqual(denied.json["error"], "plan_limit")
            self.assertNotIn(b"card_required", denied.data)
            conn.assert_called_once()

    def test_no_unknown_provider_detail_is_exposed(self):
        from unittest.mock import Mock
        r = Mock()
        for payload in [b"not-json",b"[]" ,b"{}"*4800, json.dumps({"error":{"code":self.provider}}).encode()]:
            r.read.return_value = payload
            self.assertIsNone(advisor.account_issue(r))
        r.read.return_value=b'{"error":{"type":"email_unverified"}}'
        self.assertEqual(advisor.account_issue(r),"email_unverified")
