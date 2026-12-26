"""AUTO-TRADER AI V3 - moteur de preparation multi-marches."""

import argparse
import sys

CAPITAL_INITIAL = 100.0
TARGET_CAPITAL = 150.0
MAX_LEVERAGE = 1
TIMEFRAME = "1m"

MARKETS = {
    "crypto": ["BTC/USDT", "ETH/USDT", "SOL/USDT"],
    "stocks_us": ["AAPL", "MSFT", "NVDA", "AMZN"],
    "stocks_eu": ["AIR.PA", "MC.PA", "SAP.DE"],
    "etf": ["SPY", "QQQ", "VWCE.DE"],
}


def check():
    print("AUTO-TRADER AI V3")
    print("Mode : simulation uniquement")
    print(f"Capital initial : {CAPITAL_INITIAL:.2f} EUR")
    print(f"Objectif indicatif : {TARGET_CAPITAL:.2f} EUR")
    print(f"Unite de temps : {TIMEFRAME}")
    print("Levier : desactive")

    try:
        import pandas
        import yfinance
    except ImportError as error:
        print(f"Dependance manquante : {error}")
        return 1

    print(f"pandas : {pandas.__version__}")
    print(f"yfinance : {yfinance.__version__}")
    print("Verification technique reussie.")
    print("Aucun ordre et aucune transaction executes.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    if args.check:
        sys.exit(check())

    print("Lancement normal desactive : moteur en construction.")
