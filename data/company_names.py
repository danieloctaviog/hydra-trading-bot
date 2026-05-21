"""Company name and Finnhub symbol mapping for EU/Asian stocks."""

COMPANY_MAP = {
    # UK
    "LSEG.L":    ("London Stock Exchange Group", "LSEG",   "financial exchange"),
    "SHEL.L":    ("Shell",                        "SHEL",   "oil energy"),
    "RIO.L":     ("Rio Tinto",                    "RIO",    "mining copper iron"),
    "AZN.L":     ("AstraZeneca",                  "AZN",    "pharma biotech"),
    "HSBA.L":    ("HSBC Holdings",                "HSBC",   "banking finance"),
    "BP.L":      ("BP",                           "BP",     "oil energy"),
    "ULVR.L":    ("Unilever",                     "UL",     "consumer goods"),
    # Germany
    "SAP.DE":    ("SAP",                          "SAP",    "enterprise software"),
    "SIE.DE":    ("Siemens",                      "SIEGY",  "industrial automation"),
    "BNTX.DE":   ("BioNTech",                     "BNTX",   "biotech mrna vaccine"),
    "BTCE.DE":   ("Bitcoin ETC",                  None,     "bitcoin crypto"),
    # France
    "OR.PA":     ("L'Oreal",                      "LRLCY",  "beauty cosmetics consumer"),
    "MC.PA":     ("LVMH",                         "LVMHF",  "luxury goods fashion"),
    "AIR.PA":    ("Airbus",                       "EADSY",  "aerospace defense"),
    # Netherlands
    "ASML.AS":   ("ASML Holding",                 "ASML",   "semiconductor lithography chips"),
    # Spain
    "ITX.MC":    ("Inditex Zara",                 "IDEXY",  "retail fashion zara"),
    "IBE.MC":    ("Iberdrola",                    "IBDRY",  "renewable energy wind"),
    "SAN.MC":    ("Banco Santander",              "SAN",    "banking europe"),
    "REP.MC":    ("Repsol",                       "REPYY",  "oil gas energy"),
    "MAP.MC":    ("Mapfre",                       "MPFRY",  "insurance spain"),
    "ACS.MC":    ("ACS Group",                    None,     "construction infrastructure"),
    "TEF.MC":    ("Telefonica",                   "TEF",    "telecom"),
    # Denmark
    "NOVO-B.CO": ("Novo Nordisk",                 "NVO",    "pharma diabetes obesity ozempic"),
    # ETFs — use theme keywords
    "AUCO.L":    ("iShares Copper Miners",        None,     "copper mining"),
    "URNU.L":    ("Uranium Miners ETF",           None,     "uranium nuclear energy"),
    "BATT.L":    ("Battery Metals ETF",           None,     "lithium battery electric vehicle"),
    "IGLN.L":    ("Gold ETC",                     None,     "gold precious metals inflation"),
    "CRUD.L":    ("Crude Oil ETC",                None,     "oil wti crude opec"),
    "CSPX.L":    ("S&P 500 ETF",                  None,     "sp500 us stocks federal reserve"),
    "EQQQ.L":    ("Nasdaq 100 ETF",               None,     "nasdaq tech stocks"),
    "IESU.L":    ("Energy ETF",                   None,     "sustainable energy"),
    "IITU.L":    ("Technology ETF",               None,     "technology stocks"),
    "AIGA.L":    ("Commodity ETF",                None,     "commodity agriculture metals"),
    "IUFS.L":    ("Financials ETF",               None,     "financials banking"),
}

def get_company_info(symbol: str) -> dict:
    info = COMPANY_MAP.get(symbol)
    if info:
        return {"name": info[0], "finnhub_symbol": info[1], "keywords": info[2]}
    clean = symbol.split(".")[0].replace("-USD", "").replace("-", " ")
    return {"name": clean, "finnhub_symbol": None, "keywords": clean}
