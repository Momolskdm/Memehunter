"""Revolut-X-Anbindung, Strategie, Backtest und Bot-Thread."""
import base64, json, math, os, threading, time, uuid
import numpy as np
import pandas as pd
import requests
from cryptography.hazmat.primitives import serialization

HOST, API = "https://revx.revolut.com", "/api/1.0"
STATE_FILE = "state.json"
LIVE_ALLOWED = os.getenv("LIVE") == "1"   # zweiter Schutzschalter für Echtgeld


def call(method, path, query="", body=None):
    key = serialization.load_pem_private_key(os.environ["REVX_PRIVATE_KEY"].encode(), None)
    ts = str(int(time.time() * 1000))
    raw = json.dumps(body, separators=(",", ":")) if body else ""
    sig = key.sign(f"{ts}{method}{API}{path}{query}{raw}".encode())
    r = requests.request(
        method, HOST + API + path + (f"?{query}" if query else ""), data=raw or None, timeout=20,
        headers={"X-Revx-API-Key": os.environ["REVX_API_KEY"], "X-Revx-Timestamp": ts,
                 "X-Revx-Signature": base64.b64encode(sig).decode(), "Content-Type": "application/json"})
    if not r.ok:
        raise RuntimeError(f"Revolut X {r.status_code}: {r.text[:200]}")
    return r.json() if r.content else {}


def tickers():
    return {t["symbol"].replace("/", "-"): t for t in call("GET", "/tickers")["data"]}


def candles(symbol, n=300, interval=60):
    """Nur abgeschlossene Kerzen, in Blöcken von 100 geladen."""
    step, now = interval * 60_000, int(time.time() * 1000)
    rows, until = [], now
    while len(rows) < n:
        since = until - 100 * step
        part = call("GET", f"/candles/{symbol}", f"interval={interval}&since={since}&until={until}")["data"]
        if not part:
            break
        rows += part
        until = since - 1
    df = pd.DataFrame(rows)
    if df.empty:
        raise RuntimeError(f"Keine Kerzen für {symbol}")
    df = df[df["start"] + step <= now].drop_duplicates("start").sort_values("start")
    for c in ["open", "high", "low", "close", "volume"]:
        df[c] = df[c].astype(float)
    df["timestamp"] = pd.to_datetime(df["start"], unit="ms", utc=True)
    return df.reset_index(drop=True)


def signals(df, p):
    out = df.copy()
    c = out["close"]
    fast = c.ewm(span=p["fast"], adjust=False).mean()
    slow = c.ewm(span=p["slow"], adjust=False).mean()
    d = c.diff()
    a = 1 / p["rsi"]
    gain = d.clip(lower=0).ewm(alpha=a, adjust=False).mean()
    loss = (-d.clip(upper=0)).ewm(alpha=a, adjust=False).mean()
    rsi = (100 - 100 / (1 + gain / loss.replace(0, np.nan))).fillna(100).where(gain + loss > 0, 50)
    ratio = (out["volume"] / out["volume"].rolling(20, min_periods=5).mean().replace(0, np.nan)).fillna(1)
    out["entry"] = (fast > slow) & rsi.between(45, 72) & (ratio >= p["vol"])
    out["exit"] = (fast < slow) | (rsi > 80) | (rsi < 35)
    return out


def backtest(df, cash, fee, slip, size, stop, cooldown):
    """fee, slip, size, stop als Anteile (0.01 = 1 %)."""
    start, units, cost, entry, wait = cash, 0.0, 0.0, 0.0, 999
    pnls, equity = [], []
    rows = df.to_dict("records")
    for prev, row in zip(rows, rows[1:]):
        o = row["open"]
        sell_at = None
        if units == 0:
            wait += 1
            if prev["entry"] and wait >= cooldown:
                cost = cash * size
                cash -= cost
                entry = o * (1 + slip)
                units = cost * (1 - fee) / entry
        elif prev["exit"]:
            sell_at = o
        # Stop auch in der Einstiegskerze; bei Kurslücke zählt das schlechtere Open
        if units and sell_at is None and row["low"] <= entry * (1 - stop):
            sell_at = min(o, entry * (1 - stop))
        if units and sell_at is not None:
            got = units * sell_at * (1 - slip) * (1 - fee)
            cash += got
            pnls.append(got - cost)          # inkl. beider Gebühren
            units, wait = 0.0, 0
        equity.append(cash + units * row["close"])
    eq = pd.Series(equity or [start], dtype=float)
    ret = (eq.iloc[-1] / start - 1) * 100
    dd = (eq / eq.cummax().clip(lower=start) - 1).min() * 100
    wins = sum(x > 0 for x in pnls) / len(pnls) * 100 if pnls else 0
    return {"Rendite %": round(ret, 2), "Max DD %": round(dd, 2), "Trades": len(pnls),
            "Win %": round(wins, 1), "Score": round(ret + 0.75 * dd, 2), "equity": eq}


class Bot:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop_flag = threading.Event()
        self.thread = None
        self.log = []
        self.state = {"paper": {"pos": {}, "pnl": 0.0, "seen": {}},
                      "live": {"pos": {}, "pnl": 0.0, "seen": {}}}
        if os.path.exists(STATE_FILE):
            with open(STATE_FILE) as f:
                self.state = json.load(f)

    def say(self, msg):
        self.log = [time.strftime("%d.%m. %H:%M:%S ") + msg] + self.log[:199]

    def save(self):
        with open(STATE_FILE + ".tmp", "w") as f:
            json.dump(self.state, f)
        os.replace(STATE_FILE + ".tmp", STATE_FILE)

    def running(self):
        return bool(self.thread and self.thread.is_alive())

    def start(self, cfg):
        with self.lock:
            if self.running():
                return
            if cfg["live"] and not LIVE_ALLOWED:
                raise RuntimeError("Echtgeld ist gesperrt. Setze das Secret LIVE=1.")
            self.stop_flag.clear()
            self.thread = threading.Thread(target=self.run, args=(cfg,), daemon=True)
            self.thread.start()

    def order(self, symbol, side, size_field, size):
        res = call("POST", "/orders", body={
            "client_order_id": str(uuid.uuid4()), "symbol": symbol, "side": side,
            "order_configuration": {"market": {size_field: size}}})["data"]
        for _ in range(10):
            time.sleep(1)
            o = call("GET", f"/orders/{res['venue_order_id']}")["data"]
            if o["status"] in ("filled", "cancelled", "rejected"):
                return o
        raise RuntimeError("Order-Status unklar")

    def buy(self, cfg, s, sym, price):
        spent = sum(p["cost"] for p in s["pos"].values())
        amount = min(cfg["per_trade"], cfg["budget"] + min(0, s["pnl"]) - spent)
        if amount < 1:
            return
        if not cfg["live"]:
            qty, cost = amount * (1 - cfg["fee"]) / price, amount
        else:
            o = self.order(sym, "buy", "quote_size", f"{amount:.2f}")
            gross = float(o["filled_quantity"])
            if gross <= 0:
                return self.say(f"{sym}: Kauf nicht ausgeführt")
            qty, cost = gross, float(o.get("filled_amount") or amount)
        s["pos"][sym] = {"qty": qty, "cost": cost, "entry": price}
        self.say(f"KAUF {sym} für {cost:.2f} € bei {price}")

    def sell(self, cfg, s, sym, price, why):
        p = s["pos"][sym]
        if not cfg["live"]:
            got = p["qty"] * price * (1 - cfg["fee"])
        else:
            # nie mehr verkaufen, als der Bot selbst gekauft hat
            base = sym.split("-")[0]
            free = next((float(b["available"]) for b in call("GET", "/balances")
                         if b["currency"] == base), 0.0)
            step = float(call("GET", "/configuration/pairs")[sym.replace("-", "/")]["base_step"])
            qty = math.floor(min(p["qty"], free) / step) * step
            if qty <= 0:
                raise RuntimeError(f"{sym}: kein verkaufbarer Bestand")
            o = self.order(sym, "sell", "base_size", f"{qty:.10f}".rstrip("0").rstrip("."))
            if o["status"] != "filled":
                raise RuntimeError(f"{sym}: Verkauf unvollständig")
            got = float(o.get("filled_amount") or qty * price) * (1 - cfg["fee"])
        s["pnl"] += got - p["cost"]
        del s["pos"][sym]
        self.say(f"VERKAUF {sym} ({why}), Ergebnis {got - p['cost']:+.2f} €")

    def run(self, cfg):
        s = self.state["live" if cfg["live"] else "paper"]
        self.say("Bot gestartet: " + ("ECHTGELD" if cfg["live"] else "Paper"))
        while not self.stop_flag.is_set():
            for sym in dict.fromkeys(list(s["pos"]) + cfg["symbols"]):
                trading = False
                try:
                    df = signals(candles(sym, 120), cfg["params"])
                    last, stamp = df.iloc[-1], int(df.iloc[-1]["start"])
                    t = tickers()[sym]
                    bid, ask = float(t["bid"]), float(t["ask"])
                    pos = s["pos"].get(sym)
                    new = s["seen"].get(sym) != stamp
                    if pos and (bid <= pos["entry"] * (1 - cfg["stop"]) or (new and last["exit"])):
                        trading = True
                        self.sell(cfg, s, sym, bid, "Stop" if bid <= pos["entry"] * (1 - cfg["stop"]) else "Signal")
                        s["seen"][sym] = stamp
                    elif not pos and new and last["entry"] and sym in cfg["symbols"]:
                        if (ask - bid) / ask <= 0.02:      # zu breiter Spread = zu illiquide
                            trading = True
                            self.buy(cfg, s, sym, ask)
                        s["seen"][sym] = stamp
                    self.save()
                except Exception as e:
                    self.say(f"Fehler {sym}: {e}")
                    if trading and cfg["live"]:
                        self.say("BOT ANGEHALTEN. Bitte Orders und Bestand in Revolut X prüfen!")
                        return
                time.sleep(1)
            self.stop_flag.wait(60)
        self.say("Bot gestoppt")
# Automatische Coin-Suche
BIG = {"BTC", "ETH", "SOL", "XRP", "ADA", "BNB", "LTC", "LINK", "DOT", "AVAX",
       "USDC", "USDT", "DAI", "EURC", "EURR"}


def auto_coins(n=8):
    found = []
    for sym, t in tickers().items():
        try:
            coin, currency = sym.split("-")
            bid, ask, last = float(t["bid"]), float(t["ask"]), float(t["last_price"])
            change = float(t["price_change_24h"])
            up = change / (last - change)
            liquid = float(t["quote_volume_24h"] or 0) >= 10000 and (ask - bid) / ask <= 0.015
            if currency == "EUR" and coin not in BIG and liquid and up > 0:
                found.append((up, sym))
        except Exception:
            continue
    return [sym for up, sym in sorted(found, reverse=True)[:n]]


_old_run = Bot.run


def _run_auto(self, cfg):
    def pick():
        try:
            cfg["symbols"][:] = auto_coins()
            self.say("Auswahl: " + (", ".join(cfg["symbols"]) or "nichts Passendes"))
        except Exception as e:
            self.say(f"Suche fehlgeschlagen: {e}")

    def repeat():
        while not self.stop_flag.wait(1200):
            pick()

    cfg["symbols"] = []
    pick()
    threading.Thread(target=repeat, daemon=True).start()
    _old_run(self, cfg)


Bot.run = _run_auto


# Lernen
_base_run, _base_buy, _base_sell = _old_run, Bot.buy, Bot.sell


def _buy_learn(self, cfg, s, sym, price):
    if time.time() < s.get("block", {}).get(sym, 0):
        return
    _base_buy(self, cfg, s, sym, price)


def _sell_learn(self, cfg, s, sym, price, why):
    before = s["pnl"]
    _base_sell(self, cfg, s, sym, price, why)
    if s["pnl"] < before:
        strikes = s.setdefault("strikes", {})
        strikes[sym] = strikes.get(sym, 0) + 1
        s.setdefault("block", {})[sym] = time.time() + 86400 * strikes[sym]
        self.say(f"Gelernt: {sym} brachte Verlust, {strikes[sym]} Tag(e) Pause")


def _learn(self, cfg):
    try:
        data = [candles(sym, 500) for sym in list(cfg["symbols"])[:4]]
        if not data:
            return
        size = min(cfg["per_trade"] / cfg["budget"], 1)

        def score(p, old):
            total = trades = 0
            for df in data:
                sig = signals(df, p)
                part = sig.iloc[:350] if old else sig.iloc[349:]
                r = backtest(part, 1000, cfg["fee"], 0.005, size, cfg["stop"], 3)
                total += r["Score"]
                trades += r["Trades"]
            return total if trades >= 5 else -1e9

        grid = [{"fast": f, "slow": sl, "rsi": r, "vol": v}
                for f in (5, 8, 12) for sl in (20, 30, 40)
                for r in (7, 14) for v in (1.0, 1.3, 1.8)]
        best = max(grid, key=lambda p: score(p, True))
        if score(best, False) > score(cfg["params"], False):
            cfg["params"] = best
            self.say(f"Gelernt: neue Einstellung {best}")
        else:
            self.say("Geprüft: alte Einstellung bleibt")
    except Exception as e:
        self.say(f"Lernen fehlgeschlagen: {e}")


def _run_learn(self, cfg):
    def loop():
        _learn(self, cfg)
        while not self.stop_flag.wait(1200):
            _learn(self, cfg)

    threading.Thread(target=loop, daemon=True).start()
    _base_run(self, cfg)


Bot.buy, Bot.sell, _old_run = _buy_learn, _sell_learn, _run_learn
candles.__defaults__ = (300, 15)


# Mehr Coins, Signal-Verkauf nur im Plus
auto_coins.__defaults__ = (12,)
_prev_sell = Bot.sell


def _sell_in_profit(self, cfg, s, sym, price, why):
    if why == "Signal" and price < s["pos"][sym]["entry"] * 1.005:
        return
    _prev_sell(self, cfg, s, sym, price, why)


Bot.sell = _sell_in_profit
