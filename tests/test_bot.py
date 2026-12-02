import copy
import json
import math
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from controller import Controller
from strategy import evaluate

def snapshot(symbol="EURUSD"):
    bar=int(time.time()//3600)*3600
    rows=[]
    closes=[100+i*.02 for i in range(500)]
    closes[-2]=109.1
    closes[-1]=110.1
    for i,c in enumerate(closes):
        rows.append([bar-(500-i)*3600,c-.05,c+1,c-1,c])
    return {"version":1,"symbol":symbol,"server_time":bar+60,"day_key":"test-day",
        "account":{"login":"123","server":"Demo-Test","demo":True,"currency":"USD","balance":5000,"equity":5000},
        "quote":{"bid":110.1,"ask":110.11,"age":0},"positions":[],"deals":[],"acks":[],
        "ea_trade_enabled":True,"terminal_trade_enabled":True,"ea_real_allowed":False,
        "pending_orders":0,"bars":rows}

class StrategyTests(unittest.TestCase):
    def test_buy_signal(self):
        s=snapshot();r=evaluate(s["bars"],s["server_time"])
        self.assertEqual(r.side,1)
        self.assertGreater(r.ema20,r.ema50)
        self.assertGreater(r.atr,0)

    def test_sell_is_price_mirror(self):
        s=snapshot()
        s["bars"]=[[t,220-o,220-l,220-h,220-c] for t,o,h,l,c in s["bars"]]
        self.assertEqual(evaluate(s["bars"],s["server_time"]).side,-1)

    def test_incomplete_and_bad_data_rejected(self):
        for field,value in [(0,snapshot()["server_time"]),(2,float("nan")),(3,-1)]:
            s=snapshot();s["bars"][-1][field]=value
            with self.assertRaises(ValueError):evaluate(s["bars"],s["server_time"])
        with self.assertRaises(ValueError):evaluate(snapshot()["bars"][:499],snapshot()["server_time"])

    def test_future_does_not_change_completed_signal(self):
        s=snapshot();r=evaluate(s["bars"],s["server_time"])
        self.assertEqual(r.bar,s["bars"][-1][0]+3600)
        rows=s["bars"]+[[r.bar,100,200,50,150]]
        with self.assertRaises(ValueError):evaluate(rows,s["server_time"])

    def test_market_break_keeps_history(self):
        s=snapshot()
        for row in s["bars"][:200]:row[0]-=48*3600
        self.assertEqual(evaluate(s["bars"],s["server_time"]).side,1)

class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.c=Controller(self.tmp.name)
        self.c.configure({"mode":"demo"})
    def tearDown(self):
        self.c.db.close();self.tmp.cleanup()
    def test_normal_order_and_repeated_poll(self):
        s=snapshot();first=self.c.accept(s)
        self.assertTrue(first.startswith("OPEN|"),first)
        self.assertEqual(self.c.accept(s),first)
        fields=first.split("|")
        self.assertEqual(fields[2],"1")
        self.assertAlmostEqual(float(fields[3]),25.)
        self.assertAlmostEqual(float(fields[4]),1.5*evaluate(s["bars"],s["server_time"]).atr)
        self.assertEqual(self.c.db.execute("SELECT COUNT(*) FROM commands").fetchone()[0],1)

    def test_restart_reuses_command(self):
        s=snapshot();first=self.c.accept(s)
        self.c.db.close();self.c=Controller(self.tmp.name)
        self.assertEqual(self.c.accept(s),first)
        self.assertEqual(self.c.db.execute("SELECT COUNT(*) FROM commands").fetchone()[0],1)

    def test_partial_fill_ack_uses_actual_volume_and_identifier(self):
        s=snapshot();cid=self.c.accept(s).split("|")[1]
        s["positions"]=[{"symbol":"EURUSD","position_id":"stable-42","ticket":"changed-99",
                         "risk":12.5,"has_stop":True,"mine":True,"command":cid,"volume":.05}]
        s["acks"]=[{"id":cid,"state":"OPEN","position_id":"stable-42","volume":.05,"risk":12.5}]
        reply=self.c.accept(s)
        self.assertTrue(reply.startswith("WAIT|"))
        row=self.c.db.execute("SELECT * FROM commands").fetchone()
        self.assertEqual(row["state"],"OPEN")
        self.assertEqual(json.loads(row["ack"])["volume"],.05)

    def test_lost_ack_recovered_from_broker_position(self):
        s=snapshot();cid=self.c.accept(s).split("|")[1]
        s["positions"]=[{"symbol":"EURUSD","position_id":"42","risk":20,"has_stop":True,"mine":True,"command":cid}]
        self.c.accept(s)
        row=self.c.db.execute("SELECT state,ack FROM commands").fetchone()
        self.assertEqual(row["state"],"OPEN")
        self.assertEqual(json.loads(row["ack"])["position_id"],"42")

    def test_uncertain_execution_blocks_other_symbol(self):
        s=snapshot();cid=self.c.accept(s).split("|")[1]
        s["acks"]=[{"id":cid,"state":"UNKNOWN"}];self.c.accept(s)
        self.c.configure({"symbols":["EURUSD","GBPUSD"]})
        r=self.c.accept(snapshot("GBPUSD"))
        self.assertIn("being reconciled",r)
        self.assertEqual(self.c.db.execute("SELECT COUNT(*) FROM commands").fetchone()[0],1)

    def test_disarm_only_reconciles_pending_intent(self):
        s=snapshot();cid=self.c.accept(s).split("|")[1]
        self.c.configure({"mode":"signals"})
        self.assertEqual(self.c.accept(s),"RECONCILE|"+cid)

    def test_closed_deal_and_old_ack_do_not_reopen_state(self):
        s=snapshot();cid=self.c.accept(s).split("|")[1]
        s["acks"]=[{"id":cid,"state":"OPEN","position_id":"42"}]
        s["positions"]=[{"symbol":"EURUSD","position_id":"42","risk":20,"has_stop":True,"mine":True,"command":cid}]
        self.c.accept(s)
        s["positions"]=[]
        s["acks"]=[]
        s["deals"]=[{"ticket":"out","position_id":"42","symbol":"EURUSD","time":s["server_time"],"entry":1,"reason":0,"mine":False,"net":-10}]
        self.c.accept(s)
        self.assertEqual(self.c.db.execute("SELECT state FROM commands").fetchone()[0],"CLOSED")
        s["acks"]=[{"id":cid,"state":"OPEN","position_id":"42"}];self.c.accept(s)
        self.assertEqual(self.c.db.execute("SELECT state FROM commands").fetchone()[0],"CLOSED")

    def test_new_account_rejected(self):
        self.c.accept(snapshot())
        s=snapshot();s["account"]["login"]="456"
        with self.assertRaises(ValueError):self.c.accept(s)

    def test_real_account_has_two_gates(self):
        s=snapshot();s["account"]["demo"]=False
        self.assertIn("Demo",self.c.accept(s))
        self.c.configure({"mode":"live"})
        self.assertIn("not allowed",self.c.accept(s))
        s["ea_real_allowed"]=True
        self.assertTrue(self.c.accept(s).startswith("OPEN|"))

    def test_manual_position_protected(self):
        s=snapshot()
        s["positions"]=[{"symbol":"EURUSD","position_id":"manual","risk":10,"has_stop":True,"mine":False}]
        self.assertIn("already exists",self.c.accept(s))
        s["positions"][0]["symbol"]="OTHER";s["positions"][0]["has_stop"]=False
        self.assertIn("no stop",self.c.accept(s))

    def test_daily_and_total_budget(self):
        self.c.accept(dict(snapshot(),ea_trade_enabled=False))
        s=snapshot();s["account"]["equity"]=4860
        self.assertIn("risk budget",self.c.accept(s))
        s["account"]["equity"]=4510
        self.assertIn("risk budget",self.c.accept(s))

    def test_existing_risk_reduces_new_budget(self):
        s=snapshot()
        s["positions"]=[{"symbol":"OTHER","position_id":"m","risk":140,"has_stop":True,"mine":False}]
        result=self.c.accept(s)
        self.assertTrue(result.startswith("WAIT|"),result)
        # daily spare and total exposure are exhausted, even though nominal per-trade risk is small.

    def test_quote_expiry_spread_and_cooldown(self):
        for mutate,expected in [
            (lambda s:s["quote"].update(age=10),"stale"),
            (lambda s:s.update(server_time=s["server_time"]+901),"expired"),
            (lambda s:s["quote"].update(ask=112),"Spread")]:
            s=snapshot();mutate(s);self.assertIn(expected,self.c.accept(s))
        s=snapshot()
        s["deals"]=[{"ticket":str(i),"position_id":str(i),"symbol":"EURUSD","time":s["server_time"]-i*100,
                     "entry":1,"reason":4,"mine":True,"net":-10} for i in (1,2)]
        self.assertIn("pause",self.c.accept(s))

    def test_risk_range(self):
        self.c.configure({"risk_percent":3})
        self.assertEqual(self.c.config["risk_percent"],3)
        for value in [0,3.01,float("nan")]:
            with self.assertRaises(ValueError):self.c.configure({"risk_percent":value})

if __name__=="__main__":unittest.main()
