"""MemeHunter AI v3 - Oberfläche.  Start:
streamlit run app.py --server.port 8501 --server.address 0.0.0.0
"""
import hmac, itertools, os
import pandas as pd
import streamlit as st

try:  # Secrets von Streamlit Cloud als Umgebungsvariablen bereitstellen
    for k, v in st.secrets.items():
        os.environ[k] = str(v)
except Exception:
    pass
import bot as B

st.set_page_config(page_title="MemeHunter AI", page_icon="🧠", layout="wide")
st.title("🧠 MemeHunter AI v3")

# Ohne Passwort könnte jeder mit dem Link den Bot steuern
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
    from cryptography.hazmat.primitives import serialization as S
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if "keys" not in st.session_state:
        k = Ed25519PrivateKey.generate()
        st.session_state.keys = (
            k.public_key().public_bytes(S.Encoding.PEM, S.PublicFormat.SubjectPublicKeyInfo).decode(),
            k.private_bytes(S.Encoding.PEM, S.PrivateFormat.PKCS8, S.NoEncryption()).decode())
    st.write("Öffentlicher Schlüssel (für Revolut X):")
    st.code(st.session_state.keys[0])
    st.write("Privater Schlüssel (nur in die Secrets kopieren, niemandem zeigen):")
    st.code(st.session_state.keys[1])
    st.stop()


@st.cache_resource
def get_bot():
    return B.Bot()


bot = get_bot()

with st.sidebar:
    budget = st.number_input("Bot-Budget (€)", 10.0, 100000.0, 100.0)
    per_trade = st.number_input("Pro Trade (€)", 5.0, 10000.0, 20.0)
    stop = st.slider("Stop-Loss %", 2, 40, 12) / 100
    fee = st.number_input("Gebühr pro Seite %", 0.0, 5.0, 0.25) / 100
    slip = st.number_input("Slippage % (Backtest)", 0.0, 10.0, 0.5) / 100
    cooldown = st.slider("Cooldown (Kerzen, Backtest)", 0, 24, 3)

params = st.session_state.get("params", {"fast": 8, "slow": 30, "rsi": 14, "vol": 1.3})
scan, train, run = st.tabs(["🔎 Coins finden", "🎓 Training", "🤖 Bot"])

with scan:
    wanted = st.text_input("Kandidaten", "DOGE,SHIB,PEPE,BONK,WIF,FLOKI,TRUMP,PENGU,SOL")
    if st.button("Markt scannen"):
        try:
            found = B.tickers()
            rows = []
            for coin in wanted.upper().replace(" ", "").split(","):
                t = found.get(f"{coin}-EUR")
                if not t:
                    continue
                bid, ask, last = float(t["bid"]), float(t["ask"]), float(t["last_price"])
                change = float(t["price_change_24h"])
                rows.append({"Paar": f"{coin}-EUR",
                             "24h %": round(change / (last - change) * 100, 2),
                             "Umsatz 24h €": round(float(t["quote_volume_24h"] or 0)),
                             "Spread %": round((ask - bid) / ask * 100, 2)})
            st.session_state.scan = pd.DataFrame(rows)
        except Exception as e:
            st.error(e)
    if "scan" in st.session_state:
        st.dataframe(st.session_state.scan, hide_index=True)

with train:
    coin = st.text_input("Trainings-Paar", "DOGE-EUR").upper()
    upload = st.file_uploader("oder eigene CSV (timestamp,open,high,low,close,volume)", type="csv")
    if st.button("Trainieren"):
        try:
            if upload:
                df = pd.read_csv(upload)
                df.columns = [c.strip().lower() for c in df.columns]
                df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
                df = df.dropna().sort_values("timestamp").drop_duplicates("timestamp")
            else:
                df = B.candles(coin, 1500)
            if len(df) < 200:
                raise ValueError("Mindestens 200 Kerzen nötig.")
            split = int(len(df) * 0.7)
            args = (1000, fee, slip, min(per_trade / budget, 1), stop, cooldown)
            results = []
            for f, s, r, v in itertools.product([5, 8, 12], [20, 30, 40], [7, 14], [1.0, 1.3, 1.8]):
                p = {"fast": f, "slow": s, "rsi": r, "vol": v}
                res = B.backtest(B.signals(df.iloc[:split], p), *args)
                if res["Trades"] >= 5:       # "nie handeln" darf nicht gewinnen
                    results.append((res["Score"], p))
            if not results:
                raise ValueError("Keine Einstellung mit mindestens 5 Trades.")
            best = max(results, key=lambda x: x[0])[1]
            # Indikatoren auf allen Daten berechnen, erst dann den Testteil abschneiden
            test = B.backtest(B.signals(df, best).iloc[split - 1:], *args)
            st.session_state.params = params = best
            st.session_state.result = (best, test)
        except Exception as e:
            st.error(e)
    if "result" in st.session_state:
        best, test = st.session_state.result
        st.write("Beste Einstellung:", best)
        st.write("Test auf ungesehenen Daten:", {k: v for k, v in test.items() if k != "equity"})
        st.line_chart(test["equity"])

with run:
    symbols = st.multiselect("Coins für den Bot",
                             [f"{c}-EUR" for c in wanted.upper().replace(" ", "").split(",")])
    st.caption(f"Strategie: {params}")
    live = st.toggle("Echtgeld", disabled=not B.LIVE_ALLOWED or bot.running())
    sure = st.checkbox("Ich kann das gesamte Budget verlieren") if live else True
    a, b = st.columns(2)
    if a.button("▶️ Start", disabled=bot.running() or not symbols or not sure):
        bot.start({"live": live, "symbols": symbols, "params": params, "budget": budget,
                   "per_trade": per_trade, "stop": stop, "fee": fee})
        st.rerun()
    if b.button("⏹️ Stopp", disabled=not bot.running()):
        bot.stop_flag.set()
        st.info("Stoppt nach dem laufenden Durchgang. Offene Positionen bleiben bestehen.")
    st.write("Status:", "läuft" if bot.running() else "aus")
    st.button("🔄 Aktualisieren")
    for mode, s in bot.state.items():
        st.write(f"**{mode}** · realisiert {s['pnl']:+.2f} €", s["pos"] or "keine Positionen")
    st.code("\n".join(bot.log) or "Noch keine Einträge")
