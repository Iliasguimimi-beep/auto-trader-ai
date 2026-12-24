"""AUTO-TRADER AI v2 : trading 100 % SIMULE. Rotation momentum mensuelle.
python main.py            -> une mise a jour de la simulation
python main.py backtest   -> test sur l'historique (ne modifie aucun fichier)
"""
import csv
import json
import os
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import yfinance as yf

CAPITAL = 100.0
US = ["AAPL", "MSFT", "NVDA", "AMZN", "KO", "JPM"]
EU = ["MC.PA", "AIR.PA", "TTE.PA", "SAN.PA", "SAP.DE", "SIE.DE", "ASML.AS"]
MOMENTUM = 126        # environ 6 mois de bourse
TREND = 200           # moyenne mobile de tendance
TOP = 4               # nombre de positions
KEEP_RANK = 6         # on garde une action tant qu'elle reste dans les 6 premieres
TRAIL_STOP = 0.15     # sortie si -15 % sous le plus haut depuis l'achat
FEE, FX_FEE, SLIP = 0.001, 0.0025, 0.0005
MIN_ORDER = 5.0
ORDER_DAYS = 7        # un ordre non execute expire

ROOT = Path(__file__).resolve().parent
PORTFOLIO = ROOT / "portfolio.json"
TRADES = ROOT / "trades.csv"
FIELDS = ["date", "ticker", "side", "amount_eur", "fee_eur", "pnl_eur", "reason"]


# ---------- DONNEES ----------
def download(symbol):
    for attempt in range(1, 4):
        try:
            df = yf.Ticker(symbol).history(start="2012-01-01", auto_adjust=True)
            if df is not None and not df.empty:
                df.index = pd.to_datetime([d.date() for d in df.index])
                df = df[["Open", "Close"]].dropna()
                df = df[(df > 0).all(axis=1)]
                return df[~df.index.duplicated(keep="last")].sort_index()
        except Exception as error:
            print(f"{symbol} : erreur (essai {attempt}) : {error}")
        time.sleep(3 * attempt)
    sys.exit(f"ERREUR : pas de donnees pour {symbol}. Rien n'a ete modifie.")


def load_market():
    """Tableaux en euros. Seules les journees terminees (avant aujourd'hui UTC) comptent."""
    today = pd.Timestamp(datetime.now(timezone.utc).date())
    fx = download("EURUSD=X")["Close"]
    raw = {}
    for t in US + EU:
        df = download(t)
        df = df[df.index < today]
        if (today - df.index[-1]).days > 7:
            sys.exit(f"ERREUR : donnees trop anciennes pour {t}.")
        if t in US:
            # Taux de la veille : aucune information du futur
            days = df.index.union(fx.index)
            rate = fx.reindex(days).ffill().shift(1).reindex(df.index)
            df = df.div(rate, axis=0).dropna()
        raw[t] = df
    return prepare(raw)


def prepare(raw):
    """Indicateurs calcules sur les jours de cotation propres a chaque action."""
    cols = {"open": {}, "close": {}, "sma": {}, "mom": {}}
    for t, df in raw.items():
        c = df["Close"]
        cols["open"][t] = df["Open"]
        cols["close"][t] = c
        cols["sma"][t] = c.rolling(TREND).mean()
        cols["mom"][t] = c / c.shift(MOMENTUM) - 1
    return {k: pd.DataFrame(v).sort_index() for k, v in cols.items()}


# ---------- MOTEUR (identique en simulation et en backtest) ----------
def new_state():
    return {"v": 2, "cash": CAPITAL, "positions": {}, "orders": {}, "trades": [],
            "history": {}, "last_day": "", "month": ""}


def value_of(pos, ticker, price, mkt):
    """Calcul par rapport de prix : insensible aux splits et reajustements de Yahoo."""
    entry = mkt["open"].at[pd.Timestamp(pos["entry"]), ticker] * (1 + SLIP)
    return (pos["cost"] - pos["fee"]) * price / entry


def equity(state):
    return state["cash"] + sum(p["value"] for p in state["positions"].values())


def fee_rate(ticker, fee_mult):
    return (FEE + (FX_FEE if ticker in US else 0)) * fee_mult


def execute(state, mkt, day, group, fee_mult):
    """Ordres d'un marche a son ouverture : ventes d'abord, puis achats."""
    for side in ("SELL", "BUY"):
        for t in group:
            order = state["orders"].get(t)
            price = mkt["open"].at[day, t]
            if not order or order["side"] != side or pd.isna(price):
                continue
            if (day - pd.Timestamp(order["signal"])).days > ORDER_DAYS:
                del state["orders"][t]
                continue
            if side == "SELL":
                pos = state["positions"].pop(t)
                gross = value_of(pos, t, price * (1 - SLIP), mkt)
                fee = gross * fee_rate(t, fee_mult)
                state["cash"] += gross - fee
                amount, pnl = gross - fee, gross - fee - pos["cost"]
            else:
                target = equity(state) / TOP
                waiting = any(o["side"] == "SELL" for o in state["orders"].values())
                if waiting and state["cash"] < 0.9 * target:
                    continue  # on attend l'argent d'une vente
                amount = min(state["cash"], target)
                if len(state["positions"]) >= TOP or amount < MIN_ORDER:
                    del state["orders"][t]
                    continue
                fee, pnl = amount * fee_rate(t, fee_mult), ""
                state["cash"] -= amount
                state["positions"][t] = {"entry": str(day.date()), "cost": amount,
                                         "fee": fee, "value": amount - fee}
            state["trades"].append({"date": str(day.date()), "ticker": t, "side": side,
                                    "amount_eur": round(amount, 4), "fee_eur": round(fee, 4),
                                    "pnl_eur": pnl if pnl == "" else round(pnl, 4),
                                    "reason": order["reason"]})
            del state["orders"][t]


def close_day(state, mkt, day, last):
    """A la cloture : valorisation, sorties de securite, puis rotation mensuelle."""
    signal = str(day.date())
    for t, pos in state["positions"].items():
        price = mkt["close"].at[day, t]
        if pd.isna(price):
            continue
        pos["value"] = value_of(pos, t, price, mkt)
        since = mkt["close"].loc[pd.Timestamp(pos["entry"]):day, t]
        reason = None
        if price < mkt["sma"].at[day, t]:
            reason = "sous la moyenne 200 jours"
        elif price < since.max() * (1 - TRAIL_STOP):
            reason = "stop suiveur"
        if reason:
            state["orders"][t] = {"side": "SELL", "signal": signal, "reason": reason}

    if signal[:7] != state["month"]:
        state["month"] = signal[:7]
        close, sma, mom = (last[k].loc[day] for k in ("close", "sma", "mom"))
        ranked = list(mom[(close > sma) & (mom > 0)].sort_values(ascending=False).index)
        for t in state["positions"]:
            if t not in ranked[:KEEP_RANK]:
                state["orders"][t] = {"side": "SELL", "signal": signal, "reason": "rotation"}
        state["orders"] = {t: o for t, o in state["orders"].items() if o["side"] == "SELL"}
        kept = [t for t in state["positions"] if t not in state["orders"]]
        buys = [t for t in ranked if t not in state["positions"]][:TOP - len(kept)]
        for t in buys:
            state["orders"][t] = {"side": "BUY", "signal": signal, "reason": "momentum"}
    state["history"][signal] = round(equity(state), 4)


def simulate(state, mkt, fee_mult=1.0):
    last = {k: v.ffill(limit=5) for k, v in mkt.items()}
    days = mkt["close"].index
    for day in days[days > pd.Timestamp(state["last_day"])]:
        execute(state, mkt, day, [t for t in EU if t in mkt["open"]], fee_mult)
        execute(state, mkt, day, [t for t in US if t in mkt["open"]], fee_mult)
        close_day(state, mkt, day, last)
        state["last_day"] = str(day.date())
    return state


# ---------- BILAN ----------
def stats(curve, trades):
    curve = pd.concat([pd.Series([CAPITAL], index=[curve.index[0]]), curve])
    years = max((curve.index[-1] - curve.index[0]).days / 365.25, 1 / 365.25)
    returns = curve.pct_change().dropna()
    dd = curve / curve.cummax() - 1
    under, start, longest = dd < 0, None, 0
    for d, is_under in under.items():
        start = (start or d) if is_under else None
        if start is not None:
            longest = max(longest, (d - start).days)
    pnl = [t["pnl_eur"] for t in trades if t["side"] == "SELL"]
    gains, losses = [p for p in pnl if p > 0], [p for p in pnl if p <= 0]
    mean = lambda x: sum(x) / len(x) if x else 0
    lost = -sum(losses)
    return (f"- Valeur finale : {curve.iloc[-1]:.2f} EUR\n"
            f"- Rendement annualise : {((curve.iloc[-1] / CAPITAL) ** (1 / years) - 1) * 100:.1f} %\n"
            f"- Drawdown maximal : {-dd.min() * 100:.1f} % (plus longue : {longest} jours)\n"
            f"- Volatilite annuelle : {returns.std() * 252 ** 0.5 * 100:.1f} %\n"
            f"- Sharpe (taux sans risque 0) : {returns.mean() / returns.std() * 252 ** 0.5 if returns.std() > 0 else 0:.2f}\n"
            f"- Profit factor : {sum(gains) / lost if lost else float('nan'):.2f}\n"
            f"- Ventes : {len(pnl)}, reussite {100 * len(gains) / len(pnl) if pnl else 0:.0f} %, "
            f"gain moyen {mean(gains):.2f}, perte moyenne {mean(losses):.2f}\n"
            f"- Frais : {sum(t['fee_eur'] for t in trades):.2f} EUR\n")


def publish(text):
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")


def run_test(mkt, title, start, end=None, fee_mult=1.0):
    part = {k: v.loc[:end] for k, v in mkt.items()}
    state = new_state()
    state["last_day"] = str((pd.Timestamp(start) - pd.Timedelta(days=1)).date())
    simulate(state, part, fee_mult)
    curve = pd.Series(state["history"])
    curve.index = pd.to_datetime(curve.index)
    publish(f"## {title}\n" + stats(curve, state["trades"]))


def backtest():
    global MOMENTUM
    mkt = load_market()
    run_test(mkt, "Strategie 2015 a aujourd'hui", "2015-01-01")
    run_test(mkt, "Periode 2015-2020", "2015-01-01", "2020-12-31")
    run_test(mkt, "Periode 2021 a aujourd'hui", "2021-01-01")
    run_test(mkt, "Frais doubles", "2015-01-01", fee_mult=2)
    # Reference : les memes actions, achetees a parts egales et conservees
    close = mkt["close"].ffill().loc["2015-01-01":].dropna()
    hold = (close / close.iloc[0]).mean(axis=1) * CAPITAL * (1 - FEE - FX_FEE / 2)
    publish("## Reference : acheter et conserver\n" + stats(hold, []))
    for days in (105, 147, 189):
        MOMENTUM = days
        changed = dict(mkt, mom=pd.DataFrame(
            {t: mkt["close"][t].dropna().pct_change(days) for t in mkt["close"]}
        ).reindex(mkt["close"].index))
        run_test(changed, f"Robustesse : momentum {days} jours", "2015-01-01")


# ---------- SIMULATION QUOTIDIENNE ----------
def load_state():
    if not PORTFOLIO.exists():
        sys.exit("ERREUR : portfolio.json est absent. Arret par securite.")
    try:
        state = json.loads(PORTFOLIO.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        sys.exit(f"ERREUR : portfolio.json est abime ({error}).")
    if state == {}:
        return new_state()
    if state.get("v") != 2:
        sys.exit("Ancien portefeuille detecte : sauvegardez-le, puis mettez {} dans portfolio.json.")
    return state


def write_atomic(path, text):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="")
    os.replace(tmp, path)


def save_state(state):
    write_atomic(PORTFOLIO, json.dumps(state, indent=2) + "\n")
    tmp = TRADES.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(state["trades"])
    os.replace(tmp, TRADES)


def main():
    state = load_state()
    mkt = load_market()
    if not state["last_day"]:  # premier lancement : pas d'achats retroactifs
        state["last_day"] = str(mkt["close"].index[-2].date())
    simulate(state, mkt)
    save_state(state)
    positions = [f"- {t} : {p['value']:.2f} EUR" for t, p in state["positions"].items()]
    orders = [f"- {o['side']} {t} : {o['reason']}" for t, o in state["orders"].items()]
    publish("\n".join(["# Bilan AUTO-TRADER AI (SIMULATION)",
                       f"- Derniere journee traitee : {state['last_day']}",
                       f"- Valeur totale : {equity(state):.2f} EUR",
                       f"- Liquidites : {state['cash']:.2f} EUR",
                       "## Positions", *(positions or ["- aucune"]),
                       "## Ordres en attente", *(orders or ["- aucun"])]))


if __name__ == "__main__":
    backtest() if sys.argv[1:] == ["backtest"] else main()
