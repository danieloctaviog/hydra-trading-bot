"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Interactive Brokers (IBKR) Order Executor                          ║
║  Executes trades via ib_async library (paper + live)                       ║
╚══════════════════════════════════════════════════════════════════════════════╝

REQUIREMENTS:
  1. Install: pip install ib_async
  2. Have TWS (Trader Workstation) or IB Gateway running
  3. Enable API access in TWS: Edit > Global Configuration > API > Settings
     - Check "Enable ActiveX and Socket Clients"
     - Set trusted IP to 127.0.0.1
     - Check "Download open orders on connection"
  4. Ports:
     - TWS Paper: 7497  |  TWS Live: 7496
     - Gateway Paper: 4002  |  Gateway Live: 4001

ADVANTAGES OVER DEGIRO:
  - Commissions: $0.0035/share (vs €2+/trade on DeGiro)
  - Native API (not reverse-engineered like degiro-connector)
  - Real-time streaming data included
  - Supports trailing stop orders natively
  - Portfolio sync: reads actual positions from IBKR
"""

import logging
import time
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Dict, List, Optional

logger = logging.getLogger("hydra.ibkr")

# ─────────────────────────────────────────────────────────────────────────────
# MiFID II / KID RESTRICTION — EU Retail Clients
# US-domiciled ETFs lack a KID required by EU law. Spanish retail CANNOT trade.
# ─────────────────────────────────────────────────────────────────────────────
KID_BLOCKED_US_ETFS: frozenset = frozenset({
    "SPY","QQQ","SOXL","TQQQ","ARKK","XLF","XLE","XLK",
    "GLD","SLV","IBIT","ETHE","TLT","VXX",
    "URA","URNM","REMX","COPX","LIT","USO","UNG","DBA","PALL","PPLT",
})


@dataclass
class OrderResult:
    """Result of an order execution attempt."""
    success: bool
    order_id: Optional[str] = None
    symbol: str = ""
    action: str = ""
    quantity: float = 0
    price: float = 0
    order_type: str = ""
    status: str = ""
    message: str = ""
    timestamp: str = ""
    is_paper: bool = True
    # True only when status=="Filled". PreSubmitted/Submitted = queued, not filled.
    is_filled: bool = False


class IBKRExecutor:
    """
    Handles all order execution through Interactive Brokers API.
    Supports both paper trading and live trading.
    Uses ib_async for clean async-compatible interface.
    """

    def __init__(self, config):
        self.cfg = config
        self.exec_cfg = config.execution
        self.is_paper = self.exec_cfg.paper_trading
        self._ib = None
        self._connected = False
        self.order_history: List[OrderResult] = []

        # Protected positions — NEVER trade these
        self.protected_positions: Dict[str, int] = dict(self.exec_cfg.protected_positions)

        # IBKR connection settings
        self._host = config.execution.ibkr_host
        self._port = config.execution.ibkr_paper_port if self.is_paper else config.execution.ibkr_live_port
        self._client_id = config.execution.ibkr_client_id

        # Paper trading state (used when IBKR is not connected)
        self._paper_balance_eur = self.exec_cfg.paper_initial_balance
        self._paper_balance_usd = 0.0
        self._paper_positions: Dict[str, dict] = {}
        self._paper_orders: List[dict] = []
        self._eur_usd_rate = 1.08

        # Track pending order value to avoid over-committing cash
        self._pending_order_value = 0.0

        # KID blacklist (MiFID II) + contract blacklist (Error 200)
        self._kid_blacklist: set = set(KID_BLOCKED_US_ETFS)
        self._contract_blacklist: set = set()

        # Order tracking
        self._current_cycle_order_ids: set = set()   # this cycle — never cancel
        self._trailing_stop_order_ids: set = set()  # persistent — NEVER cancel trailing stops
        self._protected_order_ids: dict = {}          # live orders — survive cycles when market open
        self._pending_fills: dict = {}                # Submitted not yet Filled
        # Timestamp when each order was placed — used for 1-min grace period
        # Key = orderId, Value = epoch float
        self._order_placed_at: dict = {}

        # Track if we're using real IBKR or internal paper simulation
        self._use_internal_paper = False

    @property
    def _paper_balance(self) -> float:
        """Total paper balance in EUR equivalent."""
        return self._paper_balance_eur + (self._paper_balance_usd / max(self._eur_usd_rate, 0.01))

    def _is_protected(self, symbol: str) -> bool:
        """Check if a symbol is in the protected positions list."""
        clean = symbol.upper().split(".")[0]
        for protected_sym in self.protected_positions:
            if protected_sym.upper() == clean:
                return True
        return False

    def _get_symbol_currency(self, symbol: str) -> str:
        """Determine trading currency. .L ETFs are mostly USD-denominated."""
        sym = symbol.upper()
        eur_suffixes = [".MC", ".DE", ".PA", ".AS", ".MI", ".CO"]
        if any(sym.endswith(s) for s in eur_suffixes):
            return "EUR"
        return "USD"  # USD and .L (LSE UCITS ETFs are USD-denominated)

    # ─────────────────────────────────────────────────────────────────────────
    # CONNECTION
    # ─────────────────────────────────────────────────────────────────────────

    def connect(self) -> bool:
        """Connect to IBKR TWS or IB Gateway. Python 3.14 compatible."""
        try:
            import asyncio
            import threading
            from ib_async import IB

            self._ib = IB()

            # Create a PERSISTENT event loop in a background thread.
            # Python 3.14 requires timeouts to run inside a proper async task.
            # A loop running in a thread provides that context.
            self._loop = asyncio.new_event_loop()

            def _run_loop():
                asyncio.set_event_loop(self._loop)
                self._loop.run_forever()

            self._loop_thread = threading.Thread(target=_run_loop, daemon=True)
            self._loop_thread.start()

            # Schedule the async connect on the background loop
            # Connect async on background loop
            self._account_id = None

            async def _do_connect():
                await self._ib.connectAsync(
                    host=self._host,
                    port=self._port,
                    clientId=self._client_id,
                )
                # Read account info INSIDE async context (safe in Python 3.14)
                if self._ib.isConnected():
                    accts = self._ib.managedAccounts()
                    self._account_id = accts[0] if accts else "unknown"

            future = asyncio.run_coroutine_threadsafe(_do_connect(), self._loop)
            future.result(timeout=15)

            if self._ib.isConnected():
                mode = "PAPER" if self.is_paper else "LIVE"
                logger.info(f"✅ Connected to IBKR ({mode}) — Account: {self._account_id}")
                logger.info(f"   Port: {self._port} | Client ID: {self._client_id}")
                self._connected = True
                self._use_internal_paper = False
                try:
                    logger.info(f"   IBKR Positions: {len(self._ib.positions())}")
                except Exception:
                    logger.info(f"   IBKR Positions: (cached data pending)")
                return True
            else:
                raise ConnectionError("Connection returned but not connected")

        except Exception as e:
            logger.warning(f"IBKR connection failed: {e}")
            logger.info("🧪 Falling back to INTERNAL paper trading mode")
            self._connected = False
            self._use_internal_paper = True
            return True  # Still OK — run in internal paper mode

    def disconnect(self):
        """Disconnect from IBKR."""
        if self._ib and self._ib.isConnected():
            self._ib.disconnect()
            logger.info("Disconnected from IBKR")
        # Stop background event loop
        if hasattr(self, '_loop') and self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        self._connected = False

    def ensure_connected(self) -> bool:
        """Ensure connection is active, reconnect if needed."""
        if self._use_internal_paper:
            return True
        if self._ib and self._ib.isConnected():
            return True
        logger.warning("IBKR disconnected, reconnecting...")
        return self.connect()

    def _run_on_loop(self, coro):
        """Run an async coroutine on the background event loop. Thread-safe."""
        import asyncio
        if not hasattr(self, '_loop') or not self._loop:
            return None
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=10)
        except Exception:
            return None

    def _sync_portfolio(self):
        """Sync current positions and cash from IBKR."""
        if not self._ib or not self._ib.isConnected():
            return

        try:
            # Read positions (non-blocking — uses cached data from connect sync)
            positions = self._ib.positions()
            logger.info(f"   IBKR Positions: {len(positions)}")
            for pos in positions:
                sym = pos.contract.symbol
                qty = pos.position
                avg = pos.avgCost
                logger.info(f"     {sym}: {qty} shares @ ${avg:.2f}")

        except Exception as e:
            logger.error(f"Portfolio sync error: {e}")

    def read_real_balances(self) -> dict:
        """Read LIVE cash balances AND positions from TWS."""
        fallback = {"cash_eur": 0.0, "cash_usd": 950.0, "eur_usd_rate": 1.08,
                    "net_liquidation": 1000.0, "available_funds": 950.0,
                    "positions": [], "source": "fallback"}
        if self._use_internal_paper or not self.ensure_connected():
            return fallback
        try:
            import asyncio

            # Force a fresh account+positions update from TWS.
            # Paper trading doesn't push data automatically on connect.
            async def _refresh_account():
                try:
                    await self._ib.reqAccountUpdatesAsync(account=self._account_id or "")
                    await asyncio.sleep(1.0)
                except Exception:
                    pass
            try:
                asyncio.run_coroutine_threadsafe(_refresh_account(), self._loop).result(timeout=6)
            except Exception:
                pass

            raw = self._ib.accountValues()
            if not raw: return fallback
            tag_map = {}
            for av in raw:
                try: val = float(av.value)
                except: continue
                tag_map.setdefault(av.tag, {})[av.currency] = val

            cash_eur = tag_map.get("CashBalance", {}).get("EUR", 0.0)
            cash_usd = tag_map.get("CashBalance", {}).get("USD", 0.0)
            if cash_eur == 0.0 and cash_usd == 0.0:
                cash_eur = tag_map.get("TotalCashBalance", {}).get("EUR", 0.0)
                cash_usd = tag_map.get("TotalCashBalance", {}).get("USD", 0.0)

            net_liq = (tag_map.get("NetLiquidation", {}).get("BASE", 0.0)
                       or tag_map.get("NetLiquidation", {}).get("USD", 0.0)
                       or tag_map.get("NetLiquidation", {}).get("EUR", 0.0))
            avail = (tag_map.get("AvailableFunds", {}).get("BASE", 0.0)
                     or tag_map.get("AvailableFunds", {}).get("USD", 0.0)
                     or tag_map.get("AvailableFunds", {}).get("EUR", 0.0))

            eur_usd = self._eur_usd_rate if self._eur_usd_rate > 0.5 else 1.08  # use cached rate first
            fx = tag_map.get("ExchangeRateToBase", {})
            if "EUR" in fx and 0.5 < fx["EUR"] < 2.0: eur_usd = fx["EUR"]
            elif "USD" in fx and 0.5 < fx["USD"] < 2.0: eur_usd = 1.0 / fx["USD"]
            elif net_liq > 0 and cash_eur > 0 and cash_usd > 0:
                d = net_liq - cash_eur
                if d > 10:
                    derived = cash_usd / d
                    if 0.80 < derived < 1.50: eur_usd = derived

            if cash_eur == 0.0 and cash_usd == 0.0 and net_liq == 0.0:
                return fallback

            positions = []
            for pos in self._ib.positions():
                if pos.position == 0: continue
                positions.append({"symbol": pos.contract.symbol, "quantity": pos.position,
                                   "avg_cost": pos.avgCost, "currency": pos.contract.currency,
                                   "exchange": pos.contract.exchange or "SMART"})
            if eur_usd > 0: self._eur_usd_rate = eur_usd
            logger.info(f"   📊 TWS raw: EUR={cash_eur:.2f} USD={cash_usd:.2f} "
                        f"NetLiq={net_liq:.2f} Avail={avail:.2f} FX={eur_usd:.4f} "
                        f"Positions={len(positions)}")
            return {"cash_eur": cash_eur, "cash_usd": cash_usd, "eur_usd_rate": eur_usd,
                    "net_liquidation": net_liq, "available_funds": avail,
                    "positions": positions,
                    "source": "ibkr_paper" if self.is_paper else "ibkr_live"}
        except Exception as e:
            logger.warning(f"read_real_balances error: {e}")
            return fallback


    # ─────────────────────────────────────────────────────────────────────────
    # CONTRACT CREATION
    # ─────────────────────────────────────────────────────────────────────────

    def _make_contract(self, symbol: str):
        """Create an IBKR contract from a symbol string."""
        from ib_async import Stock, Crypto

        currency = self._get_symbol_currency(symbol)

        # Crypto symbols
        if symbol.endswith("-USD"):
            crypto_sym = symbol.replace("-USD", "")
            return Crypto(crypto_sym, "PAXOS", "USD")

        # European stocks — map exchange
        exchange_map = {
            ".MC": ("BME", "EUR"),     # Madrid — Bolsa de Madrid
            ".DE": ("IBIS", "EUR"),    # Frankfurt/XETRA
            ".PA": ("SBF", "EUR"),     # Paris Euronext
            ".AS": ("AEB", "EUR"),     # Amsterdam Euronext
            # .L omitted — currency resolved by qualifyContractsAsync
            ".CO": ("CSE", "DKK"),     # Copenhagen
        }

        for suffix, (exchange, curr) in exchange_map.items():
            if symbol.upper().endswith(suffix):
                clean = symbol.upper().replace(suffix, "")
                return Stock(clean, exchange, curr)

        # LSE — let qualifyContractsAsync determine currency (USD for ETFs, GBP for equities)
        if symbol.upper().endswith(".L"):
            return Stock(symbol.upper().replace(".L", ""), "LSE")

        # Japanese stocks
        if symbol.endswith(".T"):
            clean = symbol.replace(".T", "")
            return Stock(clean, "TSEJ", "JPY")

        # Default: US stock via SMART routing (finds best exchange automatically)
        return Stock(symbol, "SMART", "USD")

    # ─────────────────────────────────────────────────────────────────────────
    # ORDER EXECUTION
    # ─────────────────────────────────────────────────────────────────────────

    def execute_buy(self, symbol: str, quantity: int, price: float,
                    order_type: str = "LIMIT") -> OrderResult:
        """Execute a buy order."""
        now = datetime.now(timezone.utc).isoformat()

        if self._is_protected(symbol):
            logger.warning(f"🛡️ BLOCKED: {symbol} is PROTECTED")
            return OrderResult(
                success=False, symbol=symbol, action="BUY",
                message=f"BLOCKED: {symbol} is protected.", timestamp=now,
            )

        # MiFID II / KID — block US ETFs for EU retail
        if symbol.upper() in self._kid_blacklist:
            return OrderResult(success=False, symbol=symbol, action="BUY",
                message="KID blocked (MiFID II)", timestamp=now)

        # Contract blacklist — symbols that failed qualifyContractsAsync (Error 200)
        if symbol.upper() in self._contract_blacklist:
            return OrderResult(success=False, symbol=symbol, action="BUY",
                message="Contract blacklisted (Error 200)", timestamp=now)

        if self._use_internal_paper:
            return self._paper_buy(symbol, quantity, price, order_type, now)

        return self._ibkr_order(symbol, "BUY", quantity, price, order_type, now)

    def execute_sell(self, symbol: str, quantity: int, price: float,
                     order_type: str = "LIMIT") -> OrderResult:
        """Execute a sell order. Cash account = NO short selling."""
        now = datetime.now(timezone.utc).isoformat()

        if self._is_protected(symbol):
            logger.warning(f"🛡️ BLOCKED: {symbol} is PROTECTED")
            return OrderResult(
                success=False, symbol=symbol, action="SELL",
                message=f"BLOCKED: {symbol} is protected.", timestamp=now,
            )

        # PREVENT SHORT SELLING — cash account can only sell what it owns
        if not self._use_internal_paper:
            positions = self._ib.positions() if self._ib else []
            owned_qty = 0
            for pos in positions:
                if pos.contract.symbol == symbol.split(".")[0].upper():
                    owned_qty = abs(pos.position)
                    break
            if owned_qty <= 0:
                logger.info(f"🚫 {symbol}: No position to sell (cash account, no short selling)")
                return OrderResult(
                    success=False, symbol=symbol, action="SELL",
                    message=f"No position in {symbol} (short selling not allowed)", timestamp=now,
                )
            quantity = min(quantity, int(owned_qty))

        if self._use_internal_paper:
            return self._paper_sell(symbol, quantity, price, order_type, now)

        return self._ibkr_order(symbol, "SELL", quantity, price, order_type, now)

    def _round_to_tick(self, price: float, symbol: str) -> float:
        """Round price to valid IBKR tick size based on exchange/price level."""
        # European exchanges: tick size depends on price level
        eur_suffixes = [".MC", ".DE", ".PA", ".AS", ".L", ".CO"]
        is_european = any(symbol.upper().endswith(s) for s in eur_suffixes)

        if is_european:
            if price > 1000:
                return round(price * 5) / 5      # €0.20 ticks (e.g. 1250.40)
            elif price > 100:
                return round(price * 10) / 10     # €0.10 ticks
            elif price > 50:
                return round(price * 20) / 20     # €0.05 ticks
            else:
                return round(price, 2)            # €0.01 ticks
        else:
            # US stocks: $0.01 tick
            return round(price, 2)

    def _ibkr_order(self, symbol, action, quantity, price, order_type, timestamp) -> OrderResult:
        """Execute an order. Handles cash reservation, fill tracking, and trailing stops."""
        import asyncio, time as _t
        if not self.ensure_connected():
            return OrderResult(success=False, symbol=symbol, action=action,
                message="Not connected to IBKR", timestamp=timestamp)

        price = float(price)  # numpy.float64 safety
        fx = self._eur_usd_rate or 1.08
        sym_ccy = self._get_symbol_currency(symbol)
        order_value_usd = price * quantity * (fx if sym_ccy == "EUR" else 1.0)

        if action == "BUY":
            avail = self._paper_balance_usd + (self._paper_balance_eur * fx)
            limit = avail * 0.95
            if limit < 50: limit = 50

            # Skip stocks where even 1 share exceeds total available cash
            single_share_cost = price * (fx if sym_ccy == "EUR" else 1.0)
            if single_share_cost > avail * 0.98:
                logger.info(f"🚫 {symbol}: Unaffordable — "
                           f"1 share=${single_share_cost:.0f} > portfolio=${avail:.0f}")
                return OrderResult(success=False, symbol=symbol, action=action,
                    message=f"Unaffordable: 1 share=${single_share_cost:.0f}",
                    timestamp=timestamp)

            if self._pending_order_value + order_value_usd > limit:
                logger.info(f"🚫 {symbol}: Skipped — cash limit "
                            f"(pending: ${self._pending_order_value:.0f} + "
                            f"this: ${order_value_usd:.0f} > limit: ${limit:.0f})")
                return OrderResult(success=False, symbol=symbol, action=action,
                    message="Insufficient cash", timestamp=timestamp)
            self._pending_order_value += order_value_usd  # reserve before placing

        try:
            from ib_async import MarketOrder, LimitOrder, StopOrder, StopLimitOrder
            raw_contract = self._make_contract(symbol)

            async def _do_order():
                qualified = await self._ib.qualifyContractsAsync(raw_contract)
                if not qualified or not getattr(qualified[0], 'conId', None):
                    self._contract_blacklist.add(symbol.upper())
                    logger.warning(f"⛔ {symbol} → contract blacklist (qualify failed)")
                    return None, None, f"Contract not qualified for {symbol}"
                qc = qualified[0]

                rounded = self._round_to_tick(price, symbol)
                if order_type == "MARKET":
                    order = MarketOrder(action, quantity)
                elif order_type == "STOPLOSS":
                    order = StopOrder(action, quantity, rounded)
                else:
                    order = LimitOrder(action, quantity, rounded)

                order.outsideRth = False
                order.tif = "DAY"
                trade = self._ib.placeOrder(qc, order)
                self._current_cycle_order_ids.add(trade.order.orderId)
                self._order_placed_at[trade.order.orderId] = __import__('time').time()

                for _ in range(8):
                    await asyncio.sleep(0.5)
                    if trade.orderStatus.status in (
                        "Filled", "Submitted", "PreSubmitted", "Inactive", "Cancelled"
                    ):
                        break
                return trade, qc, None

            future = asyncio.run_coroutine_threadsafe(_do_order(), self._loop)
            trade, qc, error = future.result(timeout=15)

            if error:
                if action == "BUY":
                    self._pending_order_value = max(0, self._pending_order_value - order_value_usd)
                return OrderResult(success=False, symbol=symbol, action=action,
                    message=error, timestamp=timestamp)

            status = trade.orderStatus.status
            fill_price = trade.orderStatus.avgFillPrice or price
            filled_qty = trade.orderStatus.filled or 0
            oid_str = str(trade.order.orderId)
            ccy = "$" if sym_ccy == "USD" else "€"

            if status == "Filled":
                if action == "SELL":
                    self._pending_order_value = max(0, self._pending_order_value - order_value_usd)
                self._pending_fills.pop(oid_str, None)
                self._protected_order_ids.pop(trade.order.orderId, None)
                result = OrderResult(
                    success=True, is_filled=True, order_id=oid_str,
                    symbol=symbol, action=action,
                    quantity=filled_qty if filled_qty > 0 else quantity,
                    price=fill_price if fill_price > 0 else price,
                    order_type=order_type, status=status,
                    message="IBKR order Filled", timestamp=timestamp, is_paper=self.is_paper)
                self.order_history.append(result)
                logger.info(f"{'🔵' if self.is_paper else '🔴'} IBKR {action} FILLED: "
                           f"{result.quantity}x {symbol} @ {ccy}{fill_price:.2f}")
                if action == "BUY":
                    self._place_trailing_stop_async(contract=qc, quantity=int(result.quantity),
                                                    trail_pct=7.0, symbol=symbol)
                return result

            elif status in ("Submitted", "PreSubmitted"):
                # Order accepted, queued — register so cancel_open_orders preserves it
                self._protected_order_ids[trade.order.orderId] = _t.time()
                if action == "BUY":
                    self._pending_fills[oid_str] = {
                        "symbol": symbol, "action": action, "quantity": quantity,
                        "price": price, "order_type": order_type,
                        "timestamp": timestamp, "order_value": order_value_usd,
                    }
                result = OrderResult(
                    success=True, is_filled=False, order_id=oid_str,
                    symbol=symbol, action=action, quantity=quantity, price=price,
                    order_type=order_type, status=status,
                    message=f"IBKR order queued ({status}) — waiting for market open",
                    timestamp=timestamp, is_paper=self.is_paper)
                self.order_history.append(result)
                logger.info(f"⏳ IBKR {action} QUEUED: {quantity}x {symbol} @ "
                           f"{ccy}{price:.2f} [{status}] — will fill at market open")
                return result

            else:
                # Inactive / Cancelled — release reservation
                if action == "BUY":
                    self._pending_order_value = max(0, self._pending_order_value - order_value_usd)
                # Dynamic KID detection
                reject_msg = " ".join(
                    getattr(e, "message", "") or "" for e in trade.log
                ) + (getattr(trade, "advancedError", "") or "")
                if any(k.lower() in reject_msg.lower() for k in
                       ("KID", "documento de información clave", "key information")):
                    self._kid_blacklist.add(symbol.upper())
                    logger.warning(f"⛔ {symbol} → KID blacklist (MiFID II)")
                return OrderResult(success=False, symbol=symbol, action=action,
                    message=f"Order {status}: {reject_msg[:100]}", timestamp=timestamp)

        except Exception as e:
            if action == "BUY":
                self._pending_order_value = max(0, self._pending_order_value - order_value_usd)
            logger.error(f"IBKR order error: {e}")
            return OrderResult(success=False, symbol=symbol, action=action,
                message=f"IBKR error: {e}", timestamp=timestamp)

    # ─────────────────────────────────────────────────────────────────────────
    # INTERNAL PAPER TRADING (fallback when IBKR not running)
    # ─────────────────────────────────────────────────────────────────────────

    def _paper_buy(self, symbol, quantity, price, order_type, timestamp) -> OrderResult:
        """Paper trading buy with dual currency pools."""
        cost = quantity * price
        currency = self._get_symbol_currency(symbol)

        if currency == "USD":
            if cost <= self._paper_balance_usd:
                self._paper_balance_usd -= cost
                fx_note = "paid from USD pool"
            else:
                usd_from_eur = cost - self._paper_balance_usd
                eur_needed = usd_from_eur / self._eur_usd_rate
                if eur_needed > self._paper_balance_eur:
                    return OrderResult(
                        success=False, symbol=symbol, action="BUY",
                        message=f"Insufficient funds", timestamp=timestamp, is_paper=True,
                    )
                self._paper_balance_usd = 0
                self._paper_balance_eur -= eur_needed
                fx_note = f"€{eur_needed:.2f} converted to ${usd_from_eur:.2f}"
        else:
            if cost > self._paper_balance_eur:
                return OrderResult(
                    success=False, symbol=symbol, action="BUY",
                    message=f"Insufficient EUR funds", timestamp=timestamp, is_paper=True,
                )
            self._paper_balance_eur -= cost
            fx_note = "paid from EUR pool"

        if symbol in self._paper_positions:
            pos = self._paper_positions[symbol]
            total_qty = pos["quantity"] + quantity
            pos["avg_price"] = (pos["avg_price"] * pos["quantity"] + price * quantity) / total_qty
            pos["quantity"] = total_qty
        else:
            self._paper_positions[symbol] = {
                "quantity": quantity, "avg_price": price,
                "side": "long", "currency": currency,
            }

        result = OrderResult(
            success=True, is_filled=True, order_id=f"PAPER_{int(time.time())}",
            symbol=symbol, action="BUY", quantity=quantity, price=price,
            order_type=order_type, status="FILLED",
            message=f"Paper ({fx_note})", timestamp=timestamp, is_paper=True,
        )
        self.order_history.append(result)
        ccy = "$" if currency == "USD" else "€"
        logger.info(f"📝 PAPER BUY: {quantity}x {symbol} @ {ccy}{price:.2f} ({fx_note})")
        logger.info(f"   💰 €{self._paper_balance_eur:.2f} EUR | ${self._paper_balance_usd:.2f} USD")
        return result

    def _paper_sell(self, symbol, quantity, price, order_type, timestamp) -> OrderResult:
        """Paper trading sell — proceeds stay in native currency."""
        if symbol not in self._paper_positions:
            return OrderResult(
                success=False, symbol=symbol, action="SELL",
                message=f"No position in {symbol}", timestamp=timestamp, is_paper=True,
            )

        pos = self._paper_positions[symbol]
        if pos["quantity"] < quantity:
            quantity = pos["quantity"]

        proceeds = quantity * price
        currency = pos.get("currency", self._get_symbol_currency(symbol))
        pnl = (price - pos["avg_price"]) * quantity

        if currency == "USD":
            self._paper_balance_usd += proceeds
        else:
            self._paper_balance_eur += proceeds

        pos["quantity"] -= quantity
        if pos["quantity"] <= 0:
            del self._paper_positions[symbol]

        ccy = "$" if currency == "USD" else "€"
        result = OrderResult(
            success=True, is_filled=True, order_id=f"PAPER_{int(time.time())}",
            symbol=symbol, action="SELL", quantity=quantity, price=price,
            order_type=order_type, status="FILLED",
            message=f"Paper (PnL: {ccy}{pnl:+.2f})", timestamp=timestamp, is_paper=True,
        )
        self.order_history.append(result)
        logger.info(f"📝 PAPER SELL: {quantity}x {symbol} @ {ccy}{price:.2f} (PnL: {ccy}{pnl:+.2f})")
        logger.info(f"   💰 €{self._paper_balance_eur:.2f} EUR | ${self._paper_balance_usd:.2f} USD")
        return result

    # ─────────────────────────────────────────────────────────────────────────
    # PORTFOLIO QUERY
    # ─────────────────────────────────────────────────────────────────────────

    def _place_trailing_stop_async(self, contract, quantity: int,
                                    trail_pct: float, symbol: str) -> None:
        """Place a TRAIL SELL GTC order after a BUY fills — broker-side stop."""
        import asyncio
        async def _do_trail():
            try:
                from ib_async import Order
                o = Order()
                o.action = "SELL"
                o.orderType = "TRAIL"
                o.totalQuantity = quantity
                o.trailingPercent = trail_pct
                o.tif = "GTC"
                o.outsideRth = False
                trade = self._ib.placeOrder(contract, o)
                await asyncio.sleep(0.5)
                self._trailing_stop_order_ids.add(trade.order.orderId)
                self._order_placed_at[trade.order.orderId] = __import__('time').time()
                logger.info(f"🛡️  Trailing stop: SELL {quantity}x {symbol} "
                           f"if drops {trail_pct:.0f}% from peak")
            except Exception as e:
                logger.warning(f"Trailing stop error {symbol}: {e}")
        try:
            asyncio.run_coroutine_threadsafe(_do_trail(), self._loop)
        except Exception as e:
            logger.warning(f"Trailing stop async error {symbol}: {e}")

    def check_pending_fills(self) -> list:
        """Check if any queued orders (Submitted) have now been Filled."""
        if self._use_internal_paper or not self._pending_fills:
            return []
        if not self.ensure_connected():
            return []
        import asyncio
        async def _check():
            newly_filled = []
            try:
                fills = self._ib.fills()
                for fill in fills:
                    oid = str(fill.execution.orderId)
                    if oid not in self._pending_fills:
                        continue
                    pending = self._pending_fills.pop(oid)
                    self._protected_order_ids.pop(fill.execution.orderId, None)
                    fill_qty = fill.execution.shares
                    fill_price = fill.execution.price
                    symbol = pending["symbol"]
                    action = pending["action"]
                    ccy = "$" if fill.contract.currency == "USD" else "€"
                    logger.info(f"✅ PENDING FILLED: {action} {fill_qty}x "
                                f"{symbol} @ {ccy}{fill_price:.2f}")
                    if action == "SELL":
                        self._pending_order_value = max(
                            0, self._pending_order_value - pending["order_value"])
                    newly_filled.append(OrderResult(
                        success=True, is_filled=True, order_id=oid,
                        symbol=symbol, action=action,
                        quantity=fill_qty, price=fill_price,
                        order_type=pending["order_type"], status="Filled",
                        message="Fill from pending", timestamp=pending["timestamp"],
                        is_paper=self.is_paper))
            except Exception as e:
                logger.warning(f"check_pending_fills error: {e}")
            return newly_filled
        try:
            return asyncio.run_coroutine_threadsafe(_check(), self._loop).result(timeout=10)
        except Exception as e:
            logger.warning(f"check_pending_fills timeout: {e}")
            return []


    def get_portfolio(self) -> dict:
        """Get current portfolio from IBKR or paper state."""
        if self._use_internal_paper:
            positions_value = sum(
                p["quantity"] * p["avg_price"] for p in self._paper_positions.values()
            )
            return {
                "mode": "paper_internal",
                "cash_eur": round(self._paper_balance_eur, 2),
                "cash_usd": round(self._paper_balance_usd, 2),
                "cash_total_eur_equiv": round(self._paper_balance, 2),
                "positions_value": round(positions_value, 2),
                "total_value_eur_equiv": round(self._paper_balance + positions_value, 2),
                "positions": {
                    sym: {
                        "quantity": p["quantity"],
                        "avg_price": p["avg_price"],
                        "currency": p.get("currency", "USD"),
                    }
                    for sym, p in self._paper_positions.items()
                },
            }

        if self._ib and self._ib.isConnected():
            try:
                # Use cached positions (populated during connect sync, no blocking)
                positions = self._ib.positions()

                return {
                    "mode": "ibkr_paper" if self.is_paper else "ibkr_live",
                    "cash": 0,  # Will be updated from internal tracking
                    "total_value": sum(abs(p.position) * p.avgCost for p in positions),
                    "positions": {
                        pos.contract.symbol: {
                            "quantity": pos.position,
                            "avg_price": pos.avgCost,
                            "currency": pos.contract.currency,
                        }
                        for pos in positions
                    },
                }
            except Exception as e:
                logger.error(f"IBKR portfolio query failed: {e}")

        return {"mode": "unknown", "error": "Not connected"}

    def get_order_history(self, limit: int = 50) -> List[dict]:
        """Get recent order history."""
        return [
            {
                "order_id": o.order_id,
                "symbol": o.symbol,
                "action": o.action,
                "quantity": o.quantity,
                "price": o.price,
                "status": o.status,
                "message": o.message,
                "timestamp": o.timestamp,
                "paper": o.is_paper,
            }
            for o in self.order_history[-limit:]
        ]

    def search_product(self, symbol: str) -> Optional[dict]:
        """Search for a product (compatibility with existing code)."""
        return {"id": symbol, "symbol": symbol, "name": symbol}
    def cancel_open_orders(self, market_is_open: bool = False) -> int:
        """
        Cancel stale orders at the start of each cycle.

        KEY RULE: _protected_order_ids are reset by the orchestrator each cycle.
        So at cancel time, only _current_cycle_order_ids (this cycle's brand-new
        orders) are spared. ALL orders from previous cycles get cancelled,
        whether market is open or closed — this prevents cash accumulation in IBKR.

        market_is_open only controls whether reqGlobalCancel is used (slower,
        only needed when market closed to clear cross-session ghosts).
        """
        if self._use_internal_paper or not self.ensure_connected():
            return 0
        import asyncio, time as _t

        # Clean up old entries
        cutoff = _t.time() - 3600
        self._order_placed_at = {k: v for k, v in self._order_placed_at.items() if v > cutoff}

        ORDER_MIN_AGE = 60  # give orders 1 minute to fill when market is open

        async def _do_cancel():
            try:
                cancelled = 0
                cancellable = {
                    "Submitted", "PreSubmitted", "PendingSubmit",
                    "PendingCancel", "Inactive"
                }
                now = _t.time()
                for trade in self._ib.openTrades():
                    oid = trade.order.orderId
                    if trade.orderStatus.status not in cancellable:
                        continue
                    # Never cancel trailing stop orders (they protect open positions)
                    if oid in self._trailing_stop_order_ids:
                        continue
                    # Only spare orders placed in THIS cycle
                    if oid in self._current_cycle_order_ids:
                        continue
                    # Market open: give Submitted orders 1 minute before cancelling
                    if market_is_open and trade.orderStatus.status in ("Submitted", "PreSubmitted"):
                        placed_at = self._order_placed_at.get(oid, 0)
                        age = now - placed_at
                        if age < ORDER_MIN_AGE:
                            logger.debug(
                                f"⏳ {trade.contract.symbol} #{oid} "
                                f"age={age:.0f}s < {ORDER_MIN_AGE}s — keeping"
                            )
                            continue
                    try:
                        self._ib.cancelOrder(trade.order)
                        cancelled += 1
                    except Exception:
                        pass

                # reqGlobalCancel when market closed — clears cross-session ghosts
                if not market_is_open:
                    self._ib.reqGlobalCancel()
                    await asyncio.sleep(1.2)
                    try:
                        remaining = await self._ib.reqAllOpenOrdersAsync()
                        cross = [o for o in remaining
                                 if o.orderStatus.status in cancellable
                                 and o.order.orderId not in self._current_cycle_order_ids]
                        if cross:
                            logger.debug(f"Cross-session cleared: {len(cross)}")
                    except Exception:
                        pass
                else:
                    await asyncio.sleep(0.3)

                if cancelled > 0:
                    logger.info(f"🗑️  Cancelled {cancelled} stale orders from previous cycle")
                return cancelled

            except Exception as e:
                logger.warning(f"cancel_open_orders error: {e}")
                return 0

        try:
            return asyncio.run_coroutine_threadsafe(_do_cancel(), self._loop).result(timeout=15)
        except Exception as e:
            logger.warning(f"cancel_open_orders timeout: {e}")
            return 0


    def _run_on_loop(self, coro):
        """Run an async coroutine on the background event loop. Thread-safe."""
        import asyncio
        if not hasattr(self, '_loop') or not self._loop:
            return None
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=10)
        except Exception:
            return None

    def _sync_portfolio(self):
        """Sync current positions and cash from IBKR."""
        if not self._ib or not self._ib.isConnected():
            return

        try:
            # Read positions (non-blocking — uses cached data from connect sync)
            positions = self._ib.positions()
            logger.info(f"   IBKR Positions: {len(positions)}")
            for pos in positions:
                sym = pos.contract.symbol
                qty = pos.position
                avg = pos.avgCost
                logger.info(f"     {sym}: {qty} shares @ ${avg:.2f}")

        except Exception as e:
            logger.error(f"Portfolio sync error: {e}")

    # ─────────────────────────────────────────────────────────────────────────
    # CONTRACT CREATION
    # ─────────────────────────────────────────────────────────────────────────

    def _make_contract(self, symbol: str):
        """Create an IBKR contract from a symbol string."""
        from ib_async import Stock, Crypto

        currency = self._get_symbol_currency(symbol)

        # Crypto symbols
        if symbol.endswith("-USD"):
            crypto_sym = symbol.replace("-USD", "")
            return Crypto(crypto_sym, "PAXOS", "USD")

        # European stocks — map exchange
        exchange_map = {
            ".MC": ("BME", "EUR"),     # Madrid — Bolsa de Madrid
            ".DE": ("IBIS", "EUR"),    # Frankfurt/XETRA
            ".PA": ("SBF", "EUR"),     # Paris Euronext
            ".AS": ("AEB", "EUR"),     # Amsterdam Euronext
            # .L omitted — currency resolved by qualifyContractsAsync
            ".CO": ("CSE", "DKK"),     # Copenhagen
        }

        for suffix, (exchange, curr) in exchange_map.items():
            if symbol.upper().endswith(suffix):
                clean = symbol.upper().replace(suffix, "")
                return Stock(clean, exchange, curr)

        # LSE — let qualifyContractsAsync determine currency (USD for ETFs, GBP for equities)
        if symbol.upper().endswith(".L"):
            return Stock(symbol.upper().replace(".L", ""), "LSE")

        # Japanese stocks
        if symbol.endswith(".T"):
            clean = symbol.replace(".T", "")
            return Stock(clean, "TSEJ", "JPY")

        # Default: US stock via SMART routing (finds best exchange automatically)
        return Stock(symbol, "SMART", "USD")

    # ─────────────────────────────────────────────────────────────────────────
    # ORDER EXECUTION
    # ─────────────────────────────────────────────────────────────────────────

    def execute_buy(self, symbol: str, quantity: int, price: float,
                    order_type: str = "LIMIT") -> OrderResult:
        """Execute a buy order."""
        now = datetime.now(timezone.utc).isoformat()

        if self._is_protected(symbol):
            logger.warning(f"🛡️ BLOCKED: {symbol} is PROTECTED")
            return OrderResult(
                success=False, symbol=symbol, action="BUY",
                message=f"BLOCKED: {symbol} is protected.", timestamp=now,
            )

        # MiFID II / KID — block US ETFs for EU retail
        if symbol.upper() in self._kid_blacklist:
            return OrderResult(success=False, symbol=symbol, action="BUY",
                message="KID blocked (MiFID II)", timestamp=now)

        # Contract blacklist — symbols that failed qualifyContractsAsync (Error 200)
        if symbol.upper() in self._contract_blacklist:
            return OrderResult(success=False, symbol=symbol, action="BUY",
                message="Contract blacklisted (Error 200)", timestamp=now)

        if self._use_internal_paper:
            return self._paper_buy(symbol, quantity, price, order_type, now)

        return self._ibkr_order(symbol, "BUY", quantity, price, order_type, now)

    def execute_sell(self, symbol: str, quantity: int, price: float,
                     order_type: str = "LIMIT") -> OrderResult:
        """Execute a sell order. Cash account = NO short selling."""
        now = datetime.now(timezone.utc).isoformat()

        if self._is_protected(symbol):
            logger.warning(f"🛡️ BLOCKED: {symbol} is PROTECTED")
            return OrderResult(
                success=False, symbol=symbol, action="SELL",
                message=f"BLOCKED: {symbol} is protected.", timestamp=now,
            )

        # PREVENT SHORT SELLING — cash account can only sell what it owns
        if not self._use_internal_paper:
            positions = self._ib.positions() if self._ib else []
            owned_qty = 0
            for pos in positions:
                if pos.contract.symbol == symbol.split(".")[0].upper():
                    owned_qty = abs(pos.position)
                    break
            if owned_qty <= 0:
                logger.info(f"🚫 {symbol}: No position to sell (cash account, no short selling)")
                return OrderResult(
                    success=False, symbol=symbol, action="SELL",
                    message=f"No position in {symbol} (short selling not allowed)", timestamp=now,
                )
            quantity = min(quantity, int(owned_qty))

        if self._use_internal_paper:
            return self._paper_sell(symbol, quantity, price, order_type, now)

        return self._ibkr_order(symbol, "SELL", quantity, price, order_type, now)

    def _round_to_tick(self, price: float, symbol: str) -> float:
        """Round price to valid IBKR tick size based on exchange/price level."""
        # European exchanges: tick size depends on price level
        eur_suffixes = [".MC", ".DE", ".PA", ".AS", ".L", ".CO"]
        is_european = any(symbol.upper().endswith(s) for s in eur_suffixes)

        if is_european:
            if price > 1000:
                return round(price * 5) / 5      # €0.20 ticks (e.g. 1250.40)
            elif price > 100:
                return round(price * 10) / 10     # €0.10 ticks
            elif price > 50:
                return round(price * 20) / 20     # €0.05 ticks
            else:
                return round(price, 2)            # €0.01 ticks
        else:
            # US stocks: $0.01 tick
            return round(price, 2)

    def _ibkr_order(self, symbol, action, quantity, price, order_type, timestamp) -> OrderResult:
        """Execute an order. Handles cash reservation, fill tracking, and trailing stops."""
        import asyncio, time as _t
        if not self.ensure_connected():
            return OrderResult(success=False, symbol=symbol, action=action,
                message="Not connected to IBKR", timestamp=timestamp)

        price = float(price)  # numpy.float64 safety
        fx = self._eur_usd_rate or 1.08
        sym_ccy = self._get_symbol_currency(symbol)
        order_value_usd = price * quantity * (fx if sym_ccy == "EUR" else 1.0)

        if action == "BUY":
            avail = self._paper_balance_usd + (self._paper_balance_eur * fx)
            limit = avail * 0.95
            if limit < 50: limit = 50

            # Skip stocks where even 1 share exceeds total available cash
            single_share_cost = price * (fx if sym_ccy == "EUR" else 1.0)
            if single_share_cost > avail * 0.98:
                logger.info(f"🚫 {symbol}: Unaffordable — "
                           f"1 share=${single_share_cost:.0f} > portfolio=${avail:.0f}")
                return OrderResult(success=False, symbol=symbol, action=action,
                    message=f"Unaffordable: 1 share=${single_share_cost:.0f}",
                    timestamp=timestamp)

            if self._pending_order_value + order_value_usd > limit:
                logger.info(f"🚫 {symbol}: Skipped — cash limit "
                            f"(pending: ${self._pending_order_value:.0f} + "
                            f"this: ${order_value_usd:.0f} > limit: ${limit:.0f})")
                return OrderResult(success=False, symbol=symbol, action=action,
                    message="Insufficient cash", timestamp=timestamp)
            self._pending_order_value += order_value_usd  # reserve before placing

        try:
            from ib_async import MarketOrder, LimitOrder, StopOrder, StopLimitOrder
            raw_contract = self._make_contract(symbol)

            async def _do_order():
                qualified = await self._ib.qualifyContractsAsync(raw_contract)
                if not qualified or not getattr(qualified[0], 'conId', None):
                    self._contract_blacklist.add(symbol.upper())
                    logger.warning(f"⛔ {symbol} → contract blacklist (qualify failed)")
                    return None, None, f"Contract not qualified for {symbol}"
                qc = qualified[0]

                rounded = self._round_to_tick(price, symbol)
                if order_type == "MARKET":
                    order = MarketOrder(action, quantity)
                elif order_type == "STOPLOSS":
                    order = StopOrder(action, quantity, rounded)
                else:
                    order = LimitOrder(action, quantity, rounded)

                order.outsideRth = False
                order.tif = "DAY"
                trade = self._ib.placeOrder(qc, order)
                self._current_cycle_order_ids.add(trade.order.orderId)
                self._order_placed_at[trade.order.orderId] = __import__('time').time()

                for _ in range(8):
                    await asyncio.sleep(0.5)
                    if trade.orderStatus.status in (
                        "Filled", "Submitted", "PreSubmitted", "Inactive", "Cancelled"
                    ):
                        break
                return trade, qc, None

            future = asyncio.run_coroutine_threadsafe(_do_order(), self._loop)
            trade, qc, error = future.result(timeout=15)

            if error:
                if action == "BUY":
                    self._pending_order_value = max(0, self._pending_order_value - order_value_usd)
                return OrderResult(success=False, symbol=symbol, action=action,
                    message=error, timestamp=timestamp)

            status = trade.orderStatus.status
            fill_price = trade.orderStatus.avgFillPrice or price
            filled_qty = trade.orderStatus.filled or 0
            oid_str = str(trade.order.orderId)
            ccy = "$" if sym_ccy == "USD" else "€"

            if status == "Filled":
                if action == "SELL":
                    self._pending_order_value = max(0, self._pending_order_value - order_value_usd)
                self._pending_fills.pop(oid_str, None)
                self._protected_order_ids.pop(trade.order.orderId, None)
                result = OrderResult(
                    success=True, is_filled=True, order_id=oid_str,
                    symbol=symbol, action=action,
                    quantity=filled_qty if filled_qty > 0 else quantity,
                    price=fill_price if fill_price > 0 else price,
                    order_type=order_type, status=status,
                    message="IBKR order Filled", timestamp=timestamp, is_paper=self.is_paper)
                self.order_history.append(result)
                logger.info(f"{'🔵' if self.is_paper else '🔴'} IBKR {action} FILLED: "
                           f"{result.quantity}x {symbol} @ {ccy}{fill_price:.2f}")
                if action == "BUY":
                    self._place_trailing_stop_async(contract=qc, quantity=int(result.quantity),
                                                    trail_pct=7.0, symbol=symbol)
                return result

            elif status in ("Submitted", "PreSubmitted"):
                # Order accepted, queued — register so cancel_open_orders preserves it
                self._protected_order_ids[trade.order.orderId] = _t.time()
                if action == "BUY":
                    self._pending_fills[oid_str] = {
                        "symbol": symbol, "action": action, "quantity": quantity,
                        "price": price, "order_type": order_type,
                        "timestamp": timestamp, "order_value": order_value_usd,
                    }
                result = OrderResult(
                    success=True, is_filled=False, order_id=oid_str,
                    symbol=symbol, action=action, quantity=quantity, price=price,
                    order_type=order_type, status=status,
                    message=f"IBKR order queued ({status}) — waiting for market open",
                    timestamp=timestamp, is_paper=self.is_paper)
                self.order_history.append(result)
                logger.info(f"⏳ IBKR {action} QUEUED: {quantity}x {symbol} @ "
                           f"{ccy}{price:.2f} [{status}] — will fill at market open")
                return result

            else:
                # Inactive / Cancelled — release reservation
                if action == "BUY":
                    self._pending_order_value = max(0, self._pending_order_value - order_value_usd)
                # Dynamic KID detection
                reject_msg = " ".join(
                    getattr(e, "message", "") or "" for e in trade.log
                ) + (getattr(trade, "advancedError", "") or "")
                if any(k.lower() in reject_msg.lower() for k in
                       ("KID", "documento de información clave", "key information")):
                    self._kid_blacklist.add(symbol.upper())
                    logger.warning(f"⛔ {symbol} → KID blacklist (MiFID II)")
                return OrderResult(success=False, symbol=symbol, action=action,
                    message=f"Order {status}: {reject_msg[:100]}", timestamp=timestamp)

        except Exception as e:
            if action == "BUY":
                self._pending_order_value = max(0, self._pending_order_value - order_value_usd)
            logger.error(f"IBKR order error: {e}")
            return OrderResult(success=False, symbol=symbol, action=action,
                message=f"IBKR error: {e}", timestamp=timestamp)

    # ─────────────────────────────────────────────────────────────────────────
    # INTERNAL PAPER TRADING (fallback when IBKR not running)
    # ─────────────────────────────────────────────────────────────────────────

    def _paper_buy(self, symbol, quantity, price, order_type, timestamp) -> OrderResult:
        """Paper trading buy with dual currency pools."""
        cost = quantity * price
        currency = self._get_symbol_currency(symbol)

        if currency == "USD":
            if cost <= self._paper_balance_usd:
                self._paper_balance_usd -= cost
                fx_note = "paid from USD pool"
            else:
                usd_from_eur = cost - self._paper_balance_usd
                eur_needed = usd_from_eur / self._eur_usd_rate
                if eur_needed > self._paper_balance_eur:
                    return OrderResult(
                        success=False, symbol=symbol, action="BUY",
                        message=f"Insufficient funds", timestamp=timestamp, is_paper=True,
                    )
                self._paper_balance_usd = 0
                self._paper_balance_eur -= eur_needed
                fx_note = f"€{eur_needed:.2f} converted to ${usd_from_eur:.2f}"
        else:
            if cost > self._paper_balance_eur:
                return OrderResult(
                    success=False, symbol=symbol, action="BUY",
                    message=f"Insufficient EUR funds", timestamp=timestamp, is_paper=True,
                )
            self._paper_balance_eur -= cost
            fx_note = "paid from EUR pool"

        if symbol in self._paper_positions:
            pos = self._paper_positions[symbol]
            total_qty = pos["quantity"] + quantity
            pos["avg_price"] = (pos["avg_price"] * pos["quantity"] + price * quantity) / total_qty
            pos["quantity"] = total_qty
        else:
            self._paper_positions[symbol] = {
                "quantity": quantity, "avg_price": price,
                "side": "long", "currency": currency,
            }

        result = OrderResult(
            success=True, is_filled=True, order_id=f"PAPER_{int(time.time())}",
            symbol=symbol, action="BUY", quantity=quantity, price=price,
            order_type=order_type, status="FILLED",
            message=f"Paper ({fx_note})", timestamp=timestamp, is_paper=True,
        )
        self.order_history.append(result)
        ccy = "$" if currency == "USD" else "€"
        logger.info(f"📝 PAPER BUY: {quantity}x {symbol} @ {ccy}{price:.2f} ({fx_note})")
        logger.info(f"   💰 €{self._paper_balance_eur:.2f} EUR | ${self._paper_balance_usd:.2f} USD")
        return result

    def _paper_sell(self, symbol, quantity, price, order_type, timestamp) -> OrderResult:
        """Paper trading sell — proceeds stay in native currency."""
        if symbol not in self._paper_positions:
            return OrderResult(
                success=False, symbol=symbol, action="SELL",
                message=f"No position in {symbol}", timestamp=timestamp, is_paper=True,
            )

        pos = self._paper_positions[symbol]
        if pos["quantity"] < quantity:
            quantity = pos["quantity"]

        proceeds = quantity * price
        currency = pos.get("currency", self._get_symbol_currency(symbol))
        pnl = (price - pos["avg_price"]) * quantity

        if currency == "USD":
            self._paper_balance_usd += proceeds
        else:
            self._paper_balance_eur += proceeds

        pos["quantity"] -= quantity
        if pos["quantity"] <= 0:
            del self._paper_positions[symbol]

        ccy = "$" if currency == "USD" else "€"
        result = OrderResult(
            success=True, is_filled=True, order_id=f"PAPER_{int(time.time())}",
            symbol=symbol, action="SELL", quantity=quantity, price=price,
            order_type=order_type, status="FILLED",
            message=f"Paper (PnL: {ccy}{pnl:+.2f})", timestamp=timestamp, is_paper=True,
        )
        self.order_history.append(result)
        logger.info(f"📝 PAPER SELL: {quantity}x {symbol} @ {ccy}{price:.2f} (PnL: {ccy}{pnl:+.2f})")
        logger.info(f"   💰 €{self._paper_balance_eur:.2f} EUR | ${self._paper_balance_usd:.2f} USD")
        return result

    # ─────────────────────────────────────────────────────────────────────────
    # PORTFOLIO QUERY
    # ─────────────────────────────────────────────────────────────────────────

