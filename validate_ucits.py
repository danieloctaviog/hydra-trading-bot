"""
Validates all UCITS ETF tickers against yfinance.
Run this whenever the ETF watchlist changes.

Usage:
  cd "C:/Bot de inversion/trading_bot"
  venv/Scripts/activate
  python validate_ucits.py
"""
import yfinance as yf

# These must match config/settings.py etfs list exactly
UCITS_TICKERS = {
    "CSPX.L":  "S&P 500 UCITS (replaces SPY)",
    "EQQQ.L":  "NASDAQ-100 UCITS (replaces QQQ)",
    "IITU.L":  "S&P500 IT Sector UCITS (replaces XLK)",
    "IUFS.L":  "S&P500 Financials UCITS (replaces XLF)",
    "IESU.L":  "MSCI World Energy UCITS (replaces XLE)",
    "IGLN.L":  "Physical Gold ETC (replaces GLD)",
    "ISLN.L":  "Physical Silver ETC (replaces SLV)",
    "PHPT.L":  "Physical Platinum ETC (replaces PPLT)",
    "BTCE.DE": "Physical Bitcoin ETP Xetra (replaces IBIT)",
    "AETH.L":  "Ethereum Staking ETP (replaces ETHE)",
    "URNU.L":  "Uranium Miners UCITS (replaces URA/URNM)",
    "AUCO.L":  "Copper Miners UCITS (replaces COPX)",
    "BATT.L":  "Clean Energy/Battery UCITS (replaces LIT)",
    "IDTL.L":  "US Treasury 20yr UCITS (replaces TLT)",
    "AIGA.L":  "Diversified Commodity UCITS (replaces DBA)",
    "CRUD.L":  "WTI Crude Oil ETC (replaces USO)",
}

print("Validating UCITS tickers in yfinance...\n")
ok, bad = [], []

for ticker, desc in UCITS_TICKERS.items():
    try:
        hist = yf.Ticker(ticker).history(period="5d")
        if hist.empty:
            bad.append((ticker, desc, "NO DATA"))
        else:
            price = hist["Close"].iloc[-1]
            ok.append((ticker, desc, price))
            print(f"  \u2705 {ticker:<12} {price:>10.2f}  \u2014 {desc}")
    except Exception as e:
        bad.append((ticker, desc, str(e)[:60]))

print(f"\n\u2705 {len(ok)} valid | \u274c {len(bad)} invalid")

if bad:
    print("\nINVALID \u2014 replace these in config/settings.py:")
    for t, d, e in bad:
        print(f"  \u274c {t:<12} \u2014 {d}")
        print(f"             Error: {e}")
else:
    print("\n\U0001f389 All tickers valid \u2014 watchlist ready!")
