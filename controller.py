"""Transactional command ledger. Only broker snapshots and confirmed deals change state."""
import hashlib
import json
import math
import sqlite3
import time
from pathlib import Path
from strategy import evaluate

DEFAULTS = {
    "mode": "signals", "risk_percent": 0.5, "symbols": ["EURUSD"],
    "min_stop_fraction": 0.0035, "use_bb": False, "start_balance": 5000.0,
    "daily_loss_percent": 3.0, "max_loss_percent": 10.0,
    "max_open_risk_percent": 3.0, "max_positions": 3,
    "entry_window_seconds": 900, "max_spread_fraction": 0.002,
    "max_quote_age_seconds": 5, "manual_day_reference": 0.0
}

def positive(value, label, allow_zero=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Invalid number: " + label)
    if value < 0 or (value == 0 and not allow_zero):
        raise ValueError("Number out of range: " + label)
    return float(value)

def validate_settings(config):
    result = dict(DEFAULTS, **config)
    if result["mode"] not in ("signals", "demo", "live"):
        raise ValueError("Unknown mode")
    if not 0 < positive(result["risk_percent"], "risk") <= 3:
        raise ValueError("Risk must be greater than 0 and no more than 3%")
    for key in ("start_balance", "daily_loss_percent", "max_loss_percent", "max_open_risk_percent"):
        positive(result[key], key)
    for key in ("daily_loss_percent", "max_loss_percent", "max_open_risk_percent"):
        if result[key] > 50:
            raise ValueError("Limit is too high")
    if not 1 <= result["max_positions"] <= 20 or int(result["max_positions"]) != result["max_positions"]:
        raise ValueError("Position limit must be between 1 and 20")
    if not isinstance(result["use_bb"], bool):
        raise ValueError("Invalid BB option")
    if not 0 <= positive(result["min_stop_fraction"], "minimum stop", True) <= 0.1:
        raise ValueError("Minimum stop out of range")
    positive(result["manual_day_reference"], "daily reference", True)
    symbols = result["symbols"]
    if not isinstance(symbols, list) or not symbols or len(symbols) > 20:
        raise ValueError("Enter 1 to 20 broker symbols")
    if any(not isinstance(s, str) or not s.strip() or len(s) > 64 or any(ord(c)<32 for c in s) for s in symbols):
        raise ValueError("Invalid broker symbol")
    result["symbols"] = list(dict.fromkeys(s.strip() for s in symbols))
    return result

class Controller:
    def __init__(self, directory, clock=time.time):
        self.clock = clock
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.directory / "ledger.sqlite", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS commands(
          id TEXT PRIMARY KEY, symbol TEXT, bar INTEGER, side INTEGER,
          risk REAL, stop_distance REAL, reference REAL, atr REAL,
          expires INTEGER, state TEXT, created REAL, ack TEXT,
          UNIQUE(symbol,bar));
        CREATE TABLE IF NOT EXISTS deals(
          ticket TEXT PRIMARY KEY, position_id TEXT, symbol TEXT, time INTEGER,
          entry INTEGER, reason INTEGER, mine INTEGER, net REAL);
        CREATE TABLE IF NOT EXISTS events(
          seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, text TEXT);
        """)
        self.config = validate_settings(self.get("config", DEFAULTS))
        self.latest = {}

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, json.dumps(value, ensure_ascii=False)))

    def log(self, text):
        self.db.execute("INSERT INTO events(at,text) VALUES(?,?)", (self.clock(), text))
        self.db.execute("DELETE FROM events WHERE seq <= (SELECT COALESCE(MAX(seq),0)-1000 FROM events)")

    def configure(self, updates):
        allowed = {"mode","risk_percent","symbols","min_stop_fraction","use_bb","start_balance",
                   "daily_loss_percent","max_loss_percent","max_open_risk_percent","max_positions",
                   "manual_day_reference"}
        if set(updates)-allowed:
            raise ValueError("Unknown setting")
        new = validate_settings(dict(self.config, **updates))
        with self.db:
            if new["mode"] != self.config["mode"]:
                self.log("New entries: " + new["mode"])
            self.put("config", new)
        self.config = new

    def accept(self, snapshot):
        if snapshot.get("version") != 1:
            raise ValueError("Unsupported protocol version")
        symbol = snapshot["symbol"]
        if not isinstance(symbol, str) or len(symbol) > 64:
            raise ValueError("Invalid instrument")
        account = snapshot["account"]
        login = str(account["login"])
        server = str(account["server"])
        if not login.isdigit() or not server:
            raise ValueError("Unknown account")
        if not isinstance(account.get("demo"),bool):
            raise ValueError("Account type must be a boolean")
        identity = login + "@" + server
        now = int(positive(snapshot["server_time"], "server time"))
        equity = positive(account["equity"], "equity", True)
        balance = positive(account["balance"], "balance", True)
        quote = snapshot["quote"]
        bid = positive(quote["bid"], "bid")
        ask = positive(quote["ask"], "ask")
        positive(quote["age"], "quote age", True)
        if ask < bid:
            raise ValueError("Inverted quote")
        positions = snapshot["positions"]
        if not isinstance(positions, list) or len(positions)>2000:
            raise ValueError("Invalid position list")
        for p in positions:
            positive(p["risk"], "position risk", True)
        with self.db:
            bound = self.get("account")
            if bound is None:
                self.put("account", identity)
                self.log("Connected account " + identity)
            elif bound != identity:
                raise ValueError("This state directory is bound to a different account. Use a new directory.")
            self._record_deals(snapshot.get("deals", []), positions)
            self._acknowledge(snapshot.get("acks", []), symbol)
            # Position comments reconcile a lost ACK even after app or terminal restart.
            for p in positions:
                if p.get("mine") and p.get("command"):
                    self.db.execute("UPDATE commands SET state='OPEN',ack=? WHERE id=? AND state IN ('SENT','UNKNOWN')",
                                    (json.dumps(p),p["command"]))
            active_ids = {str(p["position_id"]) for p in positions}
            # Final closing deal is authoritative only after the position is absent.
            for row in self.db.execute("SELECT id,ack FROM commands WHERE state='OPEN'").fetchall():
                ack = json.loads(row["ack"] or "{}")
                pid = str(ack.get("position_id", ""))
                if pid and pid not in active_ids and self.db.execute(
                    "SELECT 1 FROM deals WHERE position_id=? AND entry IN (1,3)", (pid,)).fetchone():
                    self.db.execute("UPDATE commands SET state='CLOSED' WHERE id=?", (row["id"],))
            self.db.execute("UPDATE commands SET state='UNKNOWN' WHERE state='SENT' AND created < ?",
                            (self.clock()-60,))
            day = str(snapshot["day_key"])
            baseline = self.get("day")
            if not baseline or baseline["key"] != day:
                baseline = {"key": day, "reference": max(balance,equity)}
                self.put("day", baseline)
                self.log("New local daily reference: " + str(baseline["reference"]))
        status = {"symbol":symbol,"received":self.clock(),"account":account,
                  "quote":quote,"positions":positions,"server_time":now}
        self.latest[symbol] = status
        cmd = self.db.execute(
            "SELECT * FROM commands WHERE symbol=? AND state IN ('SENT','UNKNOWN') ORDER BY created LIMIT 1",
            (symbol,)).fetchone()
        # Never silently re-open an uncertain execution. Same id asks the EA to reconcile.
        if cmd:
            status["reason"] = "Reconciling an existing command"
            return self.wire(cmd)
        try:
            signal = evaluate(snapshot["bars"], now, self.config["use_bb"])
        except (ValueError, TypeError, KeyError) as error:
            status["reason"] = str(error)
            return "WAIT|H1 data: " + str(error)
        status["signal"] = signal.__dict__
        reason = self.gate(snapshot, signal, baseline)
        status["reason"] = reason
        if reason:
            return "WAIT|" + reason
        cfg = self.config
        reference = max(baseline["reference"], cfg["manual_day_reference"])
        open_risk = sum(p["risk"] for p in positions)
        buffer = cfg["start_balance"] * 0.005
        money = min(
            equity * cfg["risk_percent"]/100,
            equity - cfg["start_balance"]*(1-cfg["max_loss_percent"]/100) - open_risk - buffer,
            equity - reference*(1-cfg["daily_loss_percent"]/100) - open_risk - buffer,
            equity*cfg["max_open_risk_percent"]/100 - open_risk
        )
        if money <= 0:
            status["reason"] = "No available risk budget"
            return "WAIT|" + status["reason"]
        cid = hashlib.sha256((identity+"|"+symbol+"|"+str(signal.bar)).encode()).hexdigest()[:20]
        with self.db:
            existing = self.db.execute("SELECT id FROM commands WHERE symbol=? AND bar=?",
                                       (symbol,signal.bar)).fetchone()
            if existing:
                status["reason"] = "Signal already processed"
                return "WAIT|" + status["reason"]
            self.db.execute("INSERT INTO commands VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid,symbol,signal.bar,signal.side,money,1.5*signal.atr,signal.close,signal.atr,
                 signal.bar+cfg["entry_window_seconds"],"SENT",self.clock(),None))
            self.put("input:"+cid, snapshot)
            self.log(symbol + ": command " + cid + ", risk up to " + format(money, ".2f"))
        cmd = self.db.execute("SELECT * FROM commands WHERE id=?", (cid,)).fetchone()
        status["reason"] = "Command sent"
        return self.wire(cmd)

    def gate(self, s, signal, baseline):
        cfg = self.config
        symbol = s["symbol"]
        now = int(s["server_time"])
        quote = s["quote"]
        positions = s["positions"]
        account = s["account"]
        if symbol not in cfg["symbols"]:
            return "Instrument disabled"
        if cfg["mode"] == "signals":
            return signal.reason + " · signals-only mode"
        if cfg["mode"] == "demo" and not account["demo"]:
            return "Demo account required in this mode"
        if not s.get("ea_trade_enabled") or not s.get("terminal_trade_enabled"):
            return "Trading disabled by the Expert Advisor or terminal"
        if not account["demo"] and not s.get("ea_real_allowed"):
            return "Live account not allowed by the Expert Advisor"
        if quote["age"] > cfg["max_quote_age_seconds"]:
            return "Quote is stale"
        if not signal.side:
            return signal.reason
        if not 0 <= now-signal.bar <= cfg["entry_window_seconds"]:
            return "H1 entry window expired"
        if any(p["symbol"] == symbol for p in positions):
            return "A position already exists for this instrument"
        if len(positions) >= cfg["max_positions"]:
            return "Position limit reached"
        if s.get("pending_orders"):
            return "Account has pending orders"
        if self.db.execute("SELECT 1 FROM commands WHERE state IN ('SENT','UNKNOWN')").fetchone():
            return "Another command is being reconciled"
        ids={str(p["position_id"]) for p in positions}
        for row in self.db.execute("SELECT ack FROM commands WHERE state='OPEN'"):
            known=json.loads(row["ack"] or "{}").get("position_id")
            if known and str(known) not in ids:
                return "Reconciling a missing position"
        if self.get("execution_halt"):
            return "Execution issue requires a journal review"
        if any(not p.get("has_stop") for p in positions):
            return "An account position has no stop"
        recent = self._closed(symbol, positions)
        if len(recent)>=2 and recent[0]["reason"]==4 and recent[1]["reason"]==4:
            if now-recent[0]["time"] < 86400:
                return "24-hour pause after two stop losses"
        price = quote["ask"] if signal.side>0 else quote["bid"]
        if (quote["ask"]-quote["bid"])/((quote["ask"]+quote["bid"])/2)>cfg["max_spread_fraction"]:
            return "Spread exceeds the limit"
        if abs(price-signal.close) > 0.25*signal.atr:
            return "Price moved more than 0.25 ATR"
        if 1.5*signal.atr/price < cfg["min_stop_fraction"]:
            return "Stop distance is below the minimum"
        return ""

    def _record_deals(self, deals, positions):
        if not isinstance(deals,list) or len(deals)>10000:
            raise ValueError("Too many deals")
        known={str(p["position_id"]) for p in positions if p.get("mine")}
        known.update(str(d["position_id"]) for d in deals if d.get("mine"))
        for row in self.db.execute("SELECT ack FROM commands WHERE ack IS NOT NULL"):
            pid=json.loads(row["ack"]).get("position_id")
            if pid:known.add(str(pid))
        for d in deals:
            if not d.get("mine") and str(d["position_id"]) not in known:
                continue
            self.db.execute("INSERT OR IGNORE INTO deals VALUES(?,?,?,?,?,?,?,?)",
                (str(d["ticket"]),str(d["position_id"]),d["symbol"],int(d["time"]),
                 int(d["entry"]),int(d["reason"]),1,float(d.get("net",0))))

    def _closed(self, symbol, positions):
        active={str(p["position_id"]) for p in positions}
        rows=self.db.execute("""
            SELECT position_id, MAX(time) AS time FROM deals
            WHERE symbol=? AND entry IN (1,3) GROUP BY position_id ORDER BY time DESC
        """,(symbol,)).fetchall()
        result=[]
        for row in rows:
            if row["position_id"] not in active:
                d=self.db.execute("SELECT reason FROM deals WHERE position_id=? AND entry IN (1,3) ORDER BY time DESC,ticket DESC LIMIT 1",
                                  (row["position_id"],)).fetchone()
                result.append({"time":row["time"],"reason":d["reason"]})
        return result[:2]

    def _acknowledge(self, acks, symbol):
        if not isinstance(acks,list) or len(acks)>100:
            raise ValueError("Invalid acknowledgements")
        for ack in acks:
            cid=ack.get("id","")
            row=self.db.execute("SELECT * FROM commands WHERE id=? AND symbol=?", (cid,symbol)).fetchone()
            if not row:
                continue
            state=ack.get("state")
            if state=="OPEN" and str(ack.get("position_id","")) in ("","0"):
                raise ValueError("OPEN is missing a position identifier")
            if state not in ("OPEN","REJECTED","UNKNOWN","CLOSED"):
                raise ValueError("Unknown order status")
            if row["state"]=="CLOSED" or (row["state"]=="OPEN" and state in ("UNKNOWN","REJECTED")):
                continue
            self.db.execute("UPDATE commands SET state=?,ack=? WHERE id=?",
                            (state,json.dumps(ack,ensure_ascii=False),cid))
            if ack.get("halt"):
                self.put("execution_halt",True)
            if row["state"] != state:
                self.log(row["symbol"] + ": " + state + " · " + str(ack.get("message","")))

    def wire(self, cmd):
        cfg=self.config
        if cfg["mode"]=="signals":return "RECONCILE|"+cmd["id"]
        return "OPEN|{}|{}|{:.8f}|{:.12f}|{:.12f}|{:.12f}|{}|{:.8f}|{:.8f}".format(
            cmd["id"],cmd["side"],cmd["risk"],cmd["stop_distance"],cmd["reference"],cmd["atr"],
            cmd["expires"],cfg["min_stop_fraction"],cfg["max_spread_fraction"])

    def clear_halt(self):
        latest=max(self.latest.values(),key=lambda x:x["received"],default=None)
        if not latest or self.clock()-latest["received"]>15:
            raise ValueError("A fresh MT5 connection is required")
        if latest["positions"] or self.db.execute(
            "SELECT 1 FROM commands WHERE state IN ('SENT','UNKNOWN','OPEN')").fetchone():
            raise ValueError("Review and close positions, then wait for all commands to reconcile")
        with self.db:
            self.put("execution_halt",False)
            self.log("Operator cleared the halt after verifying a flat account")
        self.configure({"mode":"signals"})

    def view(self):
        return {"config":self.config,"account":self.get("account"),"day":self.get("day"),
                "halt":bool(self.get("execution_halt")),"markets":list(self.latest.values()),
                "commands":[dict(r) for r in self.db.execute("SELECT * FROM commands ORDER BY created DESC LIMIT 50")],
                "events":[dict(r) for r in self.db.execute("SELECT * FROM events ORDER BY seq DESC LIMIT 60")]}
