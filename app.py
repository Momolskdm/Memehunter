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
<div class="hero"><h1>🚀 MemeHunter AI</h1>Finden. Testen. Traden.</div>""",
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
if not os.getenv("REVX_PRIVATE_KEY"):
    st.error("REVX_PRIVATE_KEY fehlt in den Secrets.")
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


bot = get_bot()

with st.sidebar:
    st.header("⚙️ Einstellungen")
    budget = st.number_input("Bot-Budget (€)", 10.0, 100000.0, 100.0)
    per_trade = st.number_input("Pro Trade (€)", 5.0, 10000.0, 20.0)
    stop = st.slider("Stop-Loss %", 2, 40, 12) / 100
    fee = st.number_input("Gebühr pro Seite %", 0.0, 5.0, 0.25) / 100
    slip = st.number_input("Slippage % (Training)", 0.0, 10.0, 0.5) / 100
    cooldown = st.slider("Cooldown (Training)", 0, 24, 3)
    st.caption("Änderungen gelten erst nach Stopp und Start.")

params = st.session_state.get("params", {"fast": 8, "slow": 30, "rsi": 14, "vol": 1.3})
run, train, market = st.tabs(["🤖 Bot", "🎓 Training", "📊 Markt"])

with run:
    running = bot.running()
    cfg = getattr(bot, "cfg", None)
    modes = ["🎯 Ich wähle", "🧠 Bot sucht selbst"]
    if running and cfg:
        st.session_state.mode = modes[int(cfg["auto"])]
    mode = st.radio("Modus", modes, key="mode", horizontal=True, disabled=running)
    auto = mode == modes[1]
    symbols = []
    if auto:
        st.info("Sucht alle 20 Minuten bis zu 8 steigende Coins (nicht nur Meme-Coins).")
    elif not running:
        try:
            symbols = st.multiselect("Coins (tippe z. B. SOL ein)", eur_pairs())
        except Exception as e:
            st.error(e)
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
        st.info("Stoppt gleich. Dann auf Aktualisieren tippen.")
    st.button("🔄 Aktualisieren")

    s = bot.state["live" if cfg and cfg["live"] else "paper"]
    x, y, z = st.columns(3)
    x.metric("Status", "🟢 läuft" if running else "🔴 aus")
    y.metric("Ergebnis (verkauft)", f"{s['pnl']:+.2f} €")
    z.metric("Offene Käufe", len(s["pos"]))
    if running and cfg:
        st.write("**Geld:**", "ECHTGELD" if cfg["live"] else "Spielgeld")
        st.write("**Beobachtet gerade:**", ", ".join(cfg["symbols"]) or "noch nichts")
        p = cfg["params"]
        st.caption(f"Einstellung: EMA {p['fast']}/{p['slow']}, RSI {p['rsi']}, Volumen {p['vol']}")
    for sym, pos in s["pos"].items():
        st.success(f"Gekauft: {sym} für {pos['cost']:.2f} € bei {pos['entry']}")
    paused = [sym for sym, until in s.get("block", {}).items() if until > time.time()]
    if paused:
        st.warning("Pause nach Verlust: " + ", ".join(paused))
    st.code("\n".join(bot.log) or "Noch keine Einträge. Auf Aktualisieren tippen.")

with train:
    st.caption("Rechnet an alten 15-Minuten-Kursen (etwa 2 Wochen). Es wird nichts gekauft.")
    coin = st.text_input("Trainings-Paar", "DOGE-EUR").upper()
    if st.button("🎓 Trainieren"):
        try:
            with st.spinner("Trainiere..."):
                df = B.candles(coin, 1500, 15)
                split = int(len(df) * 0.7)
                args = (1000, fee, slip, min(per_trade / budget, 1), stop, cooldown)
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
            st.session_state.result = (coin, test)
        except Exception as e:
            st.error(e)
    if "result" in st.session_state:
        name, t = st.session_state.result
        st.write(f"**Test für {name}** (Einstellung gilt ab dem nächsten Start)")
        c1, c2, c3 = st.columns(3)
        c1.metric("Test-Rendite", f"{t['Rendite %']} %")
        c2.metric("Trades", t["Trades"])
        c3.metric("Gewinn-Trades", f"{t['Win %']} %")
        if t["Rendite %"] <= 0:
            st.warning("Im Test kein Gewinn. Kein echtes Geld damit einsetzen.")

with market:
    if st.button("📊 Markt scannen"):
        try:
            rows = []
            for sym, t in B.tickers().items():
                if sym.endswith("-EUR"):
                    last, ch = float(t["last_price"]), float(t["price_change_24h"])
                    if last != ch:
                        rows.append({"Paar": sym, "24h %": round(ch / (last - ch) * 100, 2)})
            st.dataframe(pd.DataFrame(rows).sort_values("24h %", ascending=False), hide_index=True)
        except Exception as e:
            st.error(e)
