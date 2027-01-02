"""All tests use an isolated, disposable simulation database."""
from concurrent.futures import ThreadPoolExecutor
import os
import secrets
import tempfile
import time
import unittest
from unittest.mock import patch

from app import app
from control import PLANS
import paper

API = "/api/v1/paper"
T = 1800000000


class Lab(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        key = secrets.token_urlsafe(35)
        env = patch.dict(os.environ, MX16_STATE_DIR=temp.name, MX16_ADMIN_KEY=key,
                         DO701_FEED_DISABLED="1", DO701_AI_CHECK="0", DO701_NO_PAPER_CLOCK="1")
        env.start()
        self.addCleanup(env.stop)
        paper.init()
        self.admin = {"Authorization":"Bearer "+key}
        self.code = self.post("/admin",{"action":"issue"},self.admin).json["code"]
        link = self.post("/pair",{"code":self.code},{})
        self.phone = {"Authorization":"Bearer "+link.json["token"]}
        with paper.transaction() as db:
            db.execute("UPDATE lab SET expires=?", (max(int(time.time()),T)+10*86400,))

    def post(self,path,data,auth=None):
        return app.test_client().post(API+path,headers=self.phone if auth is None else auth,json=data)

    def state(self):
        return app.test_client().get(API+"/state",headers=self.phone).json

    def command(self,action,**kwargs):
        if action!="stop":
            kwargs["rev"]=self.state()["rev"]
        response = self.post("/command",dict(action=action,**kwargs))
        self.assertEqual(response.status_code,200,response.json)
        return response.json

    def run_plan(self,plan=PLANS[3],cap=25):
        self.command("settings",plan=plan,cap=cap)
        self.command("start")

    @staticmethod
    def decisions(plan,now):
        return {"EURUSD":{"decision":"CALL","confidence":85,"durationSec":60,"reason":"fixture"}}

    def test_pair_expire_revoke_and_single_use(self):
        self.assertEqual(self.post("/pair",{"code":self.code},{}).status_code,401)
        self.assertEqual(self.post("/admin",{"action":"issue"}).status_code,401)
        self.assertEqual(self.post("/command",{"action":"stop"},self.admin).status_code,401)
        code = self.post("/admin",{"action":"issue"},self.admin).json["code"]
        for _ in range(8):
            self.assertEqual(self.post("/pair",{"code":"A"*11+"0"},{}).status_code,401)
        self.assertEqual(self.post("/pair",{"code":code},{}).status_code,401)
        code = self.post("/admin",{"action":"issue"},self.admin).json["code"]
        with patch("paper.time.time",return_value=int(time.time())+181):
            self.assertEqual(self.post("/pair",{"code":code},{}).status_code,401)
        self.run_plan()
        self.post("/admin",{"action":"revoke"},self.admin)
        self.assertEqual(self.state()["error"],"link")
        with paper.transaction(False) as db:
            self.assertFalse(paper.load(db)["running"])

    def test_simultaneous_start(self):
        rev = self.state()["rev"]
        with ThreadPoolExecutor(max_workers=5) as pool:
            codes=list(pool.map(lambda _:self.post("/command",dict(action="start",rev=rev)).status_code,range(5)))
        self.assertEqual(sorted(codes),[200,409,409,409,409])
        self.command("stop")
        self.assertEqual(self.post("/command",dict(action="start",rev=rev)).status_code,409)

    def test_bad_settings_and_no_secret(self):
        rev = self.state()["rev"]
        for cap in (0,False,3.5,101):
            self.assertEqual(self.post("/command",dict(action="settings",rev=rev,plan=PLANS[0],cap=cap)).status_code,400)
        self.assertEqual(self.post("/command",dict(action="start",rev=rev,session="invalid")).status_code,400)
        self.assertNotIn(self.phone["Authorization"][7:],str(self.state()))

    def test_chart_continuity(self):
        for symbol in paper.SYMBOLS:
            rows=paper.bars(symbol,T+5)
            self.assertEqual(rows[:-1],paper.bars(symbol,T+59)[:-1])
            for a,b in zip(rows,rows[1:]):
                self.assertEqual(a["close"],b["open"])
                self.assertEqual(b["time"]-a["time"],60)
            self.assertEqual(rows[-1]["close"],paper.bars(symbol,T+5,1)[0]["close"])

    def test_stop_during_analysis(self):
        self.run_plan()
        def race(plan,now):
            self.command("stop")
            return self.decisions(plan,now)
        paper.tick(lambda:T+54,race)
        paper.tick(lambda:T+60,self.decisions)
        self.assertEqual(self.state()["history"],[])
        self.assertFalse(self.state()["running"])

    def test_held_signal_stop_and_restart(self):
        self.run_plan()
        paper.tick(lambda:T+54,self.decisions)
        self.assertEqual(self.state()["pending"],"EURUSD")
        self.command("stop")
        paper.init()
        paper.tick(lambda:T+60,self.decisions)
        self.assertFalse(self.state()["running"])
        self.assertFalse(self.state()["history"])

    def test_single_entry_and_settle_after_stop(self):
        self.run_plan()
        for ts in (54,54,59,60,60,61):
            paper.tick(lambda:T+ts,self.decisions)
        self.command("stop")
        self.assertIsNone(self.state()["history"][0]["outcome"])
        paper.init()
        paper.tick(lambda:T+180,self.decisions)
        state=self.state()
        self.assertEqual(len(state["history"]),1)
        self.assertIn(state["history"][0]["outcome"],("win","flat","loss"))
        self.assertFalse(state["running"])

    def test_expired_and_late(self):
        self.run_plan()
        paper.tick(lambda:T+54,self.decisions)
        paper.tick(lambda:T+62,self.decisions)
        self.assertEqual(self.state()["message"],"missed")
        self.assertFalse(self.state()["history"])
        with paper.transaction() as db:
            db.execute("UPDATE lab SET expires=?",(T+70,))
        paper.tick(lambda:T+114,self.decisions)
        self.assertEqual(self.state()["error"],"link")

    def test_sar_recomputed_at_boundary(self):
        self.run_plan(PLANS[0])
        paper.tick(lambda:T+54,self.decisions)
        self.assertEqual(self.state()["scanned"],0)
        paper.tick(lambda:T+60,self.decisions)
        self.assertEqual(self.state()["history"][0]["expiry"],T+120)

    def test_full_day_simulated_clock(self):
        self.run_plan(cap=25)
        start=T-T%86400
        for minute in range(1440):
            ts=start+minute*60
            for offset in (0,54):
                paper.tick(lambda:ts+offset,self.decisions)
        rows=self.state()["history"]
        self.assertEqual(len(rows),25)
        self.assertEqual(len(set(r["minute"] for r in rows)),25)
        self.assertTrue(all(r["outcome"] for r in rows))
        paper.tick(lambda:start+86400,self.decisions)
        self.assertEqual(len(self.state()["history"]),26)

    def test_real_js_engine(self):
        for plan in PLANS:
            signals=paper.scan(plan,T+54)
            self.assertEqual(set(signals),set(paper.SYMBOLS))
            if plan=="sum_reasons":
                self.assertTrue(any(s["decision"]!="WAIT" for s in signals.values()))
