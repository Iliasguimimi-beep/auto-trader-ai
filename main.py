"""AUTO-TRADER AI : robot de trading 100 % SIMULE (aucun argent reel, aucun courtier)."""
import csv
import json
import os
import sys
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

# ---------------- REGLAGES ----------------
CAPITAL_INITIAL = 100.0
TICKERS_US = ["AAPL", "MSFT", "NVDA", "AMZN", "KO", "JPM"]
TICKERS_EU = ["MC.PA", "AIR.PA", "TTE.PA", "SAN.PA", "SAP.DE", "SIE.DE", "ASML.AS"]
FX = "EURUSD=X"          # 1 euro = x dollars
MAX_POSITIONS = 4        # environ 25 EUR par position
STOP_LOSS = 0.05         # -5 %
TAKE_PROFIT = 0.10       # +10 %
FEE_RATE = 0.001         # frais simules : 0,1 %
FX_FEE_RATE = 0.0025     # change simule pour les actions US : 0,25 %
SLIPPAGE = 0.0005        # ecart de prix simule : 0,05 %
MIN_BARS = 60            # historique minimum (jours de bourse)
MAX_AGE_DAYS = 5         # au-dela, les donnees sont trop anciennes
MIN_ORDER = 5.0          # ordre minimum en euros
COOLDOWN_DAYS = 5        # pause avant de racheter une action vendue

ROOT = Path(__file__).resolve().parent
PORTFOLIO = ROOT / "portfolio.json"
TRADES = ROOT / "trades.csv"
FIELDS = ["id", "date", "ticker", "side", "quantity", "price", "currency",
          "eurusd", "amount_eur", "fee_eur", "pnl_eur", "cash_after", "reason"]


def is_us(ticker):
    return ticker in TICKERS_US


def market_hours(ticker):
    """Fuseau, ouverture et fermeture de la bourse."""
    if is_us(ticker):
        return ZoneInfo("America/New_York"), dtime(9, 30), dtime(16, 0)
    return ZoneInfo("Europe/Paris"), dtime(9, 0), dtime(17, 30)


# ---------------- DONNEES ----------------
def download(symbol, tries=3):
    """Cours journaliers. Renvoie None en cas d'echec (rien n'est invente)."""
    for attempt in range(1, tries + 1):
        try:
            df = yf.Ticker(symbol).history(period="1y", interval="1d",
                                           auto_adjust=False, actions=True)
            if df is not None and not df.empty:
                df = df.dropna(subset=["Open", "High", "Low", "Close"])
                df = df[(df[["Open", "High", "Low", "Close"]] > 0).all(axis=1)]
                df.index = [d.date() for d in df.index]
                return df[~df.index.duplicated(keep="last")].sort_index()
            print(f"{symbol} : reponse vide (essai {attempt})")
        except Exception as error:  # reseau, limite Yahoo, format modifie...
            print(f"{symbol} : erreur (essai {attempt}) : {error}")
        time.sleep(2 * attempt)
    return None


def complete_bars(df, ticker, now):
    """Garde seulement les journees terminees (fermeture + 30 minutes)."""
    tz, _, close = market_hours(ticker)
    keep = [now >= datetime.combine(d, close, tz) + timedelta(minutes=30) for d in df.index]
    return df[keep]


def fx_rate(fx, day):
    """Taux EUR/USD du jour, ou du dernier jour connu (5 jours maximum)."""
    if fx is None:
        return None
    past = fx[fx.index <= day]
    if past.empty or (day - past.index[-1]).days > MAX_AGE_DAYS:
        return None
    return float(past["Close"].iloc[-1])


# ---------------- ANALYSE ----------------
def indicators(df):
    df = df.copy()
    close = df["Close"]
    df["SMA20"] = close.rolling(20).mean()
    df["SMA50"] = close.rolling(50).mean()
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    total = gain + loss
    df["RSI"] = (100 * gain / total).where(total > 0, 50)
    df["MACD"] = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    df["SIGNAL"] = df["MACD"].ewm(span=9, adjust=False).mean()
    return df


def buy_signal(df):
    """Tendance haussiere + MACD repasse au-dessus depuis 3 jours max + RSI raisonnable."""
    last = df.iloc[-1]
    above = df["MACD"] > df["SIGNAL"]
    recent_cross = above.iloc[-1] and not above.iloc[-4:-1].all()
    return bool(last["SMA20"] > last["SMA50"] and last["Close"] > last["SMA50"]
                and recent_cross and 40 <= last["RSI"] <= 70)


def sell_signal(df):
    last = df.iloc[-1]
    if last["RSI"] > 75:
        return "RSI > 75"
    if last["SMA20"] < last["SMA50"] and last["MACD"] < last["SIGNAL"]:
        return "tendance retournee"
    return None


# ---------------- SAUVEGARDE ----------------
def write_atomic(path, text):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load_state():
    """Ne remet JAMAIS le portefeuille a zero tout seul."""
    if not PORTFOLIO.exists():
        sys.exit("ERREUR : portfolio.json est absent. Arret par securite.")
    try:
        state = json.loads(PORTFOLIO.read_text(encoding="utf-8"))
        for key in ("cash", "positions", "orders", "trades", "equity_history"):
            state[key]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        sys.exit(f"ERREUR : portfolio.json est abime ({error}). Arret par securite.")
    if TRADES.exists():
        with TRADES.open(encoding="utf-8", newline="") as f:
            if len(list(csv.DictReader(f))) > len(state["trades"]):
                sys.exit("ERREUR : trades.csv contient plus de lignes que portfolio.json.")
    return state


def save_state(state):
    """portfolio.json est la reference ; trades.csv est reconstruit a partir de lui."""
    write_atomic(PORTFOLIO, json.dumps(state, indent=2, ensure_ascii=False) + "\n")
    tmp = TRADES.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(state["trades"])
    os.replace(tmp, TRADES)


def already_done(state, trade_id):
    return any(t["id"] == trade_id for t in state["trades"])


def record(state, **trade):
    trade["cash_after"] = round(state["cash"], 4)
    state["trades"].append({k: trade.get(k, "") for k in FIELDS})
    print(f"SIMULATION {trade['side']} {trade['ticker']} le {trade['date']} "
          f"({trade['amount_eur']} EUR) : {trade['reason']}")


# ---------------- TRANSACTIONS SIMULEES ----------------
def equity(state):
    value = state["cash"]
    for p in state["positions"].values():
        value += p["last_value_eur"]
    return value


def buy(state, ticker, day, open_price, rate, reason):
    trade_id = f"{ticker}:BUY:{day}"
    budget = round(min(state["cash"], equity(state) / MAX_POSITIONS), 4)
    if (already_done(state, trade_id) or ticker in state["positions"]
            or len(state["positions"]) >= MAX_POSITIONS or budget < MIN_ORDER):
        return
    fee = budget * (FEE_RATE + (FX_FEE_RATE if is_us(ticker) else 0))
    price = open_price * (1 + SLIPPAGE)
    quantity = (budget - fee) / (price / rate)
    state["cash"] = round(state["cash"] - budget, 4)
    state["positions"][ticker] = {
        "quantity": quantity, "entry_price": price, "entry_date": str(day),
        "stop": price * (1 - STOP_LOSS), "take_profit": price * (1 + TAKE_PROFIT),
        "cost_eur": budget, "last_value_eur": budget - fee, "last_checked": "",
        "splits": [],
    }
    record(state, id=trade_id, date=str(day), ticker=ticker, side="BUY",
           quantity=round(quantity, 8), price=round(price, 4),
           currency="USD" if is_us(ticker) else "EUR",
           eurusd=round(rate, 5) if is_us(ticker) else "",
           amount_eur=round(budget, 4), fee_eur=round(fee, 4), pnl_eur="", reason=reason)


def sell(state, ticker, day, market_price, rate, reason):
    trade_id = f"{ticker}:SELL:{day}"
    p = state["positions"].get(ticker)
    if p is None or already_done(state, trade_id):
        return
    price = market_price * (1 - SLIPPAGE)
    gross = p["quantity"] * price / rate
    fee = gross * (FEE_RATE + (FX_FEE_RATE if is_us(ticker) else 0))
    net = gross - fee
    state["cash"] = round(state["cash"] + net, 4)
    del state["positions"][ticker]
    record(state, id=trade_id, date=str(day), ticker=ticker, side="SELL",
           quantity=round(p["quantity"], 8), price=round(price, 4),
           currency="USD" if is_us(ticker) else "EUR",
           eurusd=round(rate, 5) if is_us(ticker) else "",
           amount_eur=round(net, 4), fee_eur=round(fee, 4),
           pnl_eur=round(net - p["cost_eur"], 4), reason=reason)


def apply_splits(state, data):
    """Ajuste les positions si une action a ete divisee (split)."""
    for ticker, p in state["positions"].items():
        if ticker not in data or "Stock Splits" not in data[ticker]:
            continue
        raw = data[ticker]
        for day, ratio in raw["Stock Splits"].items():
            if ratio > 0 and str(day) > p["entry_date"] and str(day) not in p["splits"]:
                p["quantity"] *= float(ratio)
                for key in ("entry_price", "stop", "take_profit"):
                    p[key] /= float(ratio)
                p["splits"].append(str(day))


def replay(state, bars, fx):
    """Rejoue dans l'ordre les journees pas encore traitees (ordres, stop, take-profit)."""
    days = sorted({d for df in bars.values() for d in df.index})
    blocked = set()
    for day in days:
        todays = [t for t, df in bars.items() if day in df.index and t not in blocked]
        # 1) A l'ouverture : d'abord les ventes, puis les achats
        for side in ("SELL", "BUY"):
            for ticker in todays:
                order = state["orders"].get(ticker)
                if not order or order["side"] != side:
                    continue
                tz, opening, _ = market_hours(ticker)
                # L'ordre doit avoir ete cree AVANT cette ouverture (pas de triche)
                if datetime.combine(day, opening, tz) <= datetime.fromisoformat(order["created_at"]):
                    continue
                rate = fx_rate(fx, day) if is_us(ticker) else 1.0
                if rate is None:
                    blocked.add(ticker)
                    continue
                price = float(bars[ticker].loc[day, "Open"])
                if side == "SELL":
                    sell(state, ticker, day, price, rate, order["reason"])
                elif (day - date.fromisoformat(order["signal_date"])).days <= MAX_AGE_DAYS:
                    buy(state, ticker, day, price, rate, order["reason"])
                del state["orders"][ticker]
        # 2) Pendant la journee : stop-loss et take-profit
        for ticker in todays:
            p = state["positions"].get(ticker)
            if (not p or ticker in blocked or str(day) < p["entry_date"]
                    or str(day) <= p["last_checked"]):
                continue
            rate = fx_rate(fx, day) if is_us(ticker) else 1.0
            if rate is None:
                blocked.add(ticker)
                continue
            bar = bars[ticker].loc[day]
            p["last_checked"] = str(day)
            p["last_value_eur"] = p["quantity"] * float(bar["Close"]) / rate
            # Si les deux niveaux sont touches le meme jour : stop d'abord (prudent)
            if bar["Low"] <= p["stop"]:
                sell(state, ticker, day, min(float(bar["Open"]), p["stop"]), rate, "stop-loss")
            elif bar["High"] >= p["take_profit"]:
                sell(state, ticker, day, max(float(bar["Open"]), p["take_profit"]), rate, "take-profit")
            if ticker not in state["positions"]:
                state["orders"].pop(ticker, None)


def recently_sold(state, ticker, today):
    return any(t["ticker"] == ticker and t["side"] == "SELL"
               and (today - date.fromisoformat(t["date"])).days < COOLDOWN_DAYS
               for t in state["trades"])


def new_orders(state, bars, now):
    """Cree des ordres en attente, executes a la prochaine ouverture."""
    candidates = []
    for ticker, df in bars.items():
        if len(df) < MIN_BARS:
            print(f"{ticker} : historique insuffisant, ignore")
            continue
        last_day = df.index[-1]
        if (now.date() - last_day).days > MAX_AGE_DAYS:
            print(f"{ticker} : donnees trop anciennes ({last_day}), ignore")
            continue
        if ticker in state["orders"]:
            continue
        df = indicators(df)
        order = {"signal_date": str(last_day), "created_at": now.isoformat()}
        if ticker in state["positions"]:
            reason = sell_signal(df)
            if reason:
                state["orders"][ticker] = {**order, "side": "SELL", "reason": reason}
        elif buy_signal(df) and not recently_sold(state, ticker, now.date()):
            candidates.append((float(df["RSI"].iloc[-1]), ticker,
                               {**order, "side": "BUY", "reason": "SMA+MACD+RSI"}))
    pending_buys = sum(o["side"] == "BUY" for o in state["orders"].values())
    slots = max(0, MAX_POSITIONS - len(state["positions"]) - pending_buys)
    if state["cash"] >= MIN_ORDER:
        for _, ticker, order in sorted(candidates, key=lambda c: (c[0], c[1]))[:slots]:
            state["orders"][ticker] = order


# ---------------- BILAN ----------------
def report(state, now, available, total_symbols):
    value = equity(state)
    today = str(now.date())
    history = [h for h in state["equity_history"] if h["date"] != today]
    history.append({"date": today, "equity": round(value, 4)})
    state["equity_history"] = history

    peak, drawdown = CAPITAL_INITIAL, 0.0
    for h in history:
        peak = max(peak, h["equity"])
        drawdown = max(drawdown, (peak - h["equity"]) / peak)
    sells = [t for t in state["trades"] if t["side"] == "SELL"]
    wins = sum(float(t["pnl_eur"]) > 0 for t in sells)
    realized = sum(float(t["pnl_eur"]) for t in sells)
    fees = sum(float(t["fee_eur"]) for t in state["trades"])

    lines = [
        "# Bilan AUTO-TRADER AI (SIMULATION)",
        f"- Execution : {now:%Y-%m-%d %H:%M} UTC",
        f"- Actions avec donnees : {available}/{total_symbols}",
        f"- Valeur totale : {value:.2f} EUR ({(value / CAPITAL_INITIAL - 1) * 100:+.2f} %)",
        f"- Liquidites : {state['cash']:.2f} EUR",
        f"- Gain/perte realise : {realized:+.2f} EUR",
        f"- Frais simules : {fees:.2f} EUR",
        f"- Ventes : {len(sells)} dont {wins} gagnantes",
        f"- Plus forte baisse : {drawdown * 100:.2f} %",
        "## Positions",
    ]
    lines += [f"- {t} : valeur {p['last_value_eur']:.2f} EUR (cout {p['cost_eur']:.2f} EUR)"
              for t, p in state["positions"].items()] or ["- aucune"]
    lines.append("## Ordres en attente")
    lines += [f"- {o['side']} {t} : {o['reason']}" for t, o in state["orders"].items()] or ["- aucun"]
    text = "\n".join(lines) + "\n"
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text)


def main():
    now = datetime.now(timezone.utc)
    state = load_state()
    symbols = TICKERS_US + TICKERS_EU
    data = {}
    for ticker in symbols:
        df = download(ticker)
        if df is not None:
            data[ticker] = df
    if not data:
        sys.exit("ERREUR : aucune donnee recue. Rien n'a ete modifie.")
    fx = download(FX)
    if fx is None:
        print("Taux EUR/USD indisponible : actions US ignorees cette fois.")
        data_ok = {t: df for t, df in data.items() if not is_us(t)}
    else:
        data_ok = data

    bars = {t: complete_bars(df, t, now) for t, df in data_ok.items()}
    bars = {t: df for t, df in bars.items() if not df.empty}
    apply_splits(state, {t: data_ok[t] for t in bars})
    replay(state, bars, fx)
    # Un achat rejoue apres un split utilise deja des cours ajustes
    for ticker, p in state["positions"].items():
        if ticker in bars and "Stock Splits" in data_ok[ticker]:
            splits = data_ok[ticker]["Stock Splits"]
            known = {str(d) for d, ratio in splits.items() if ratio > 0}
            p["splits"] = sorted(set(p["splits"]) | known)
    new_orders(state, bars, now)
    report(state, now, len(data), len(symbols))
    save_state(state)


if __name__ == "__main__":
    main()
