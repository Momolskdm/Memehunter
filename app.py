import hmac, itertools, os, time
import pandas as pd
import streamlit as st

try:
    for k, v in st.secrets.items():
        os.environ[k] = str(v)
except Exception:
    pass
os.environ["TZ"] = "Europe/Berlin"
time.tzset()
import bot as B

st.set_page_config(page_title="MemeHunter AI", page_icon="🚀", layout="wide")
st.markdown("""<style>
.hero{padding:24px;border-radius:22px;margin-bottom:18px;color:white;
background:linear-gradient(135deg,#6d28d9,#db2777,#f59e0b)}
.hero h1{color:white;margin:0;padding:0}
div[data-testid="stMetric"]{border:1px solid rgba(168,85,247,.5);border-radius:16px;
padding:14px;background:rgba(168,85,247,.12)}
.stButton button{border-radius:14px;min-height:3.2rem;font-weight:700;width:100%}
</style>
<div class="hero"><h1>🚀 MemeHunter AI</h1>Live dabei, was dein Bot macht.</div>""",
            unsafe_allow_html=True)

password = os.getenv("APP_PASSWORD")
if not password:
    st.error("Bitte zuerst das Secret APP_PASSWORD setzen.")
    st.stop()
if not st.session_state.get("ok"):
    entered = st.text_input("Passwort", type="password")
    if entered and hmac.compare_digest(entered.encode(), password.encode()):
        st.session_state.ok = True
        st.rerun()
    st.stop()


def run_mode(self, cfg):
    (B._run_auto if cfg.get("auto") else B._old_run)(self, cfg)


B.Bot.run = run_mode


@st.cache_resource
def get_bot():
    return B.Bot()


@st.cache_data(ttl=600)
def eur_pairs():
    return sorted(s for s in B.tickers() if s.endswith("-EUR"))


@st.cache_data(ttl=10)
def prices():
    return {s: float(t["bid"]) for s, t in B.tickers().items()}


@st.cache_data(ttl=60)
def reason(sym, p):
    df = B.candles(sym, 120)
    c = df["close"]
    fast = c.ewm(span=p["fast"], adjust=False).mean().iloc[-1]
    slow = c.ewm(span=p["slow"], adjust=False).mean().iloc[-1]
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / p["rsi"], adjust=False).mean().iloc[-1]
    down = (-d.clip(upper=0)).ewm(alpha=1 / p["rsi"], adjust=False).mean().iloc[-1]
    rsi = 100 * up / (up + down) if up + down else 50
    vol = df["volume"].iloc[-1] / (df["volume"].tail(20).mean() or 1)
    if fast <= slow:
        return "⏳ wartet: Kurs steigt noch nicht"
    if rsi > 72:
        return "⏳ wartet: schon zu stark gestiegen"
    if rsi < 45:
        return "⏳ wartet: zu schwach"
    if vol < p["vol"]:
        return "⏳ wartet: zu wenig Handel"
    return "🔥 Kaufsignal"


bot = get_bot()

with st.sidebar:
    st.header("⚙️ Einstellungen")
    budget = st.number_input("Bot-Budget (€)", 10.0, 100000.0, 100.0)
    per_trade = st.number_input("Pro Trade (€)", 5.0, 10000.0, 8.0)
    stop = st.slider("Stop-Loss %", 2, 40, 12) / 100
    fee = st.number_input("Gebühr pro Seite %", 0.0, 5.0, 0.09) / 100
    st.caption("Änderungen gelten erst nach Stopp und Start.")

params = st.session_state.get("params", {"fast": 8, "slow": 30, "rsi": 14, "vol": 1.3})
run, train = st.tabs(["🤖 Bot", "🎓 Training"])


@st.fragment(run_every=10)
def live_view():
    cfg = getattr(bot, "cfg", None)
    running = bot.running()
    s = bot.state["live" if cfg and cfg["live"] else "paper"]
    try:
        now = prices()
    except Exception:
        now = {}
    open_pnl = sum(p["qty"] * now.get(sym, p["entry"]) - p["cost"] for sym, p in s["pos"].items())
    if running:
        step = B.candles.__defaults__[1] * 60
        left = int(step - time.time() % step)
        st.success(f"🟢 Bot arbeitet. Nächste Entscheidung in {left // 60}:{left % 60:02d} Minuten.")
    else:
        st.error("🔴 Bot ist aus. Unten auf Start tippen.")
    x, y, z = st.columns(3)
    x.metric("Verkauft", f"{s['pnl']:+.2f} €")
    y.metric("Offen", f"{open_pnl:+.2f} €")
    z.metric("Zusammen", f"{s['pnl'] + open_pnl:+.2f} €")
    if running and cfg:
        rows = []
        for sym in dict.fromkeys(list(s["pos"]) + cfg["symbols"]):
            pos = s["pos"].get(sym)
            try:
                if pos:
                    change = (now[sym] / pos["entry"] - 1) * 100
                    text = f"💰 gekauft für {pos['cost']:.2f} €, {change:+.1f} %"
                else:
                    text = reason(sym, cfg["params"])
            except Exception:
                text = "⚠️ keine Daten"
            rows.append({"Coin": sym, "Was gerade passiert": text})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    st.subheader("📜 Protokoll")
    icons = {"KAUF": "🛒", "VERKAUF": "💸", "Auswahl": "🔎", "Gelernt": "🧠", "Fehler": "⚠️"}
    for line in bot.log[:15]:
        icon = next((i for k, i in icons.items() if f" {k}" in line), "•")
        st.write(f"{icon} {line}")
    st.caption(f"Stand {time.strftime('%H:%M:%S')}, aktualisiert sich selbst.")


with run:
    running = bot.running()
    modes = ["🎯 Ich wähle", "🧠 Bot sucht selbst"]
    mode = st.radio("Modus", modes, index=1, horizontal=True, disabled=running)
    auto = mode == modes[1]
    symbols = []
    if not auto and not running:
        symbols = st.multiselect("Coins", eur_pairs())
    live = st.toggle("Echtgeld", disabled=not B.LIVE_ALLOWED or running)
    sure = st.checkbox("Ich kann das gesamte Budget verlieren") if live else True
    a, b = st.columns(2)
    if a.button("▶️ Start", type="primary",
                disabled=running or not (auto or symbols) or not sure):
        bot.cfg = {"auto": auto, "live": live, "symbols": list(symbols), "params": params,
                   "budget": budget, "per_trade": per_trade, "stop": stop, "fee": fee}
        bot.start(bot.cfg)
        st.rerun()
    if b.button("⏹️ Stopp", disabled=not running):
        bot.stop_flag.set()
        st.toast("Bot stoppt gleich.")
    live_view()

with train:
    st.caption("Rechnet an alten Kursen. Es wird nichts gekauft.")
    coin = st.text_input("Trainings-Paar", "DOGE-EUR").upper()
    if st.button("🎓 Trainieren"):
        try:
            with st.spinner("Trainiere..."):
                df = B.candles(coin, 1500)
                split = int(len(df) * 0.7)
                args = (1000, fee, 0.005, min(per_trade / budget, 1), stop, 3)
                results = []
                for f, sl, r, v in itertools.product([5, 8, 12], [20, 30, 40], [7, 14], [1.0, 1.3, 1.8]):
                    p = {"fast": f, "slow": sl, "rsi": r, "vol": v}
                    res = B.backtest(B.signals(df.iloc[:split], p), *args)
                    if res["Trades"] >= 5:
                        results.append((res["Score"], p))
                if not results:
                    raise ValueError("Zu wenige Trades zum Trainieren.")
                best = max(results, key=lambda t: t[0])[1]
                test = B.backtest(B.signals(df, best).iloc[split - 1:], *args)
            st.session_state.params = best
            st.metric("Test-Rendite", f"{test['Rendite %']} %")
            st.line_chart(test["equity"])
        except Exception as e:
            st.error(e)
          

@st.cache_data(ttl=60)
def kurs(sym):
    return B.candles(sym, 96).set_index("timestamp")["close"]


@st.fragment(run_every=15)
def trading_now():
    st.subheader("💹 Damit handelt er gerade")
    cfg = getattr(bot, "cfg", None)
    s = bot.state["live" if cfg and cfg["live"] else "paper"]
    if not s["pos"]:
        st.info("⏳ Gerade ist nichts gekauft. Er wartet auf ein Signal.")
    for sym, p in s["pos"].items():
        st.markdown(f"## 🪙 {sym.split('-')[0]}")
        st.caption(f"Gekauft für {p['cost']:.2f} € zum Kurs {p['entry']}")
        try:
            st.line_chart(kurs(sym))
        except Exception:
            st.write("Kursbild gerade nicht verfügbar.")


trading_now()


@st.cache_data(ttl=15)
def jetzt_preise():
    return {k: float(t["bid"]) for k, t in B.tickers().items()}


@st.fragment(run_every=15)
def kasse():
    st.subheader("💰 Deine Kasse")
    cfg = getattr(bot, "cfg", None)
    s = bot.state["live" if cfg and cfg["live"] else "paper"]
    try:
        preise = jetzt_preise()
    except Exception:
        return st.write("Kurse gerade nicht verfügbar.")
    bezahlt = sum(p["cost"] for p in s["pos"].values())
    wert = sum(p["qty"] * preise.get(k, p["entry"]) for k, p in s["pos"].items())
    kassenstand = s["pnl"] - bezahlt
    a, b, c = st.columns(3)
    a.metric("Kasse", f"{kassenstand:+.2f} €")
    b.metric("Coins sind gerade wert", f"{wert:.2f} €")
    c.metric("Wenn du jetzt verkaufst", f"{kassenstand + wert:+.2f} €")




if not hasattr(B, "_zaehler"):
    B._zaehler = (B.Bot.buy, B.Bot.sell)

    def _kauf(self, cfg, s, sym, price):
        neu = sym not in s["pos"]
        B._zaehler[0](self, cfg, s, sym, price)
        if neu and sym in s["pos"]:
            s["aus"] = s.get("aus", 0) + s["pos"][sym]["cost"]
            self.save()

    def _verkauf(self, cfg, s, sym, price, why):
        cost, vorher = s["pos"][sym]["cost"], s["pnl"]
        B._zaehler[1](self, cfg, s, sym, price, why)
        if sym not in s["pos"]:
            s["zurueck"] = s.get("zurueck", 0) + cost + s["pnl"] - vorher
            self.save()

    B.Bot.buy, B.Bot.sell = _kauf, _verkauf


@st.fragment(run_every=15)
def drei_zahlen():
    st.subheader("💰 Deine Kasse")
    cfg = getattr(bot, "cfg", None)
    s = bot.state["live" if cfg and cfg["live"] else "paper"]
    try:
        now = prices()
    except Exception:
        return st.write("Kurse gerade nicht verfügbar.")
    wert = sum(p["qty"] * now.get(k, p["entry"]) for k, p in s["pos"].items())
    aus, rein = s.get("aus", 0), s.get("zurueck", 0) + wert
    a, b, c = st.columns(3)
    a.metric("Ausgegeben (mit Gebühren)", f"{-aus:.2f} €")
    b.metric("Durch Trades (inkl. offene Coins)", f"+{rein:.2f} €")
    c.metric("Insgesamt", f"{rein - aus:+.2f} €")




if not hasattr(B, "_zaehler"):
    B._zaehler = (B.Bot.buy, B.Bot.sell)

    def _kauf(self, cfg, s, sym, price):
        neu = sym not in s["pos"]
        B._zaehler[0](self, cfg, s, sym, price)
        if neu and sym in s["pos"]:
            s["aus"] = s.get("aus", 0) + s["pos"][sym]["cost"]
            self.save()

    def _verkauf(self, cfg, s, sym, price, why):
        cost, vorher = s["pos"][sym]["cost"], s["pnl"]
        B._zaehler[1](self, cfg, s, sym, price, why)
        if sym not in s["pos"]:
            s["zurueck"] = s.get("zurueck", 0) + cost + s["pnl"] - vorher
            self.save()

    B.Bot.buy, B.Bot.sell = _kauf, _verkauf


@st.fragment(run_every=15)
def drei_zahlen():
    st.subheader("💰 Deine Kasse")
    cfg = getattr(bot, "cfg", None)
    s = bot.state["live" if cfg and cfg["live"] else "paper"]
    try:
        now = prices()
    except Exception:
        return st.write("Kurse gerade nicht verfügbar.")
    wert = sum(p["qty"] * now.get(k, p["entry"]) for k, p in s["pos"].items())
    aus, rein = s.get("aus", 0), s.get("zurueck", 0) + wert
    a, b, c = st.columns(3)
    a.metric("Ausgegeben (mit Gebühren)", f"{-aus:.2f} €")
    b.metric("Durch Trades (inkl. offene Coins)", f"+{rein:.2f} €")
    c.metric("Insgesamt", f"{rein - aus:+.2f} €")


drei_zahlen()
