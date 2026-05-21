"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — DeGiro Order Executor                                              ║
║  Executes trades via degiro-connector library (paper + live)                ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import logging
import time
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Dict, List, Optional

logger = logging.getLogger("hydra.executor")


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


class DeGiroExecutor:
    """
    Handles all order execution through DeGiro's API.
    Supports both paper trading and live trading modes.
    """

    def __init__(self, config):
        self.cfg = config
        self.exec_cfg = config.execution
        self.is_paper = self.exec_cfg.paper_trading
        self._trading_api = None
        self._connected = False
        self.order_history: List[OrderResult] = []

        # Protected positions — NEVER trade these
        self.protected_positions: Dict[str, int] = dict(self.exec_cfg.protected_positions)

        # Paper trading state — DUAL CURRENCY POOLS
        # EUR pool: from deposits. Used for EU stocks and initial USD conversions.
        # USD pool: from US stock sales. Reused for US stock buys (no FX cost).
        self._paper_balance_eur = self.exec_cfg.paper_initial_balance  # Starting EUR
        self._paper_balance_usd = 0.0  # Starts at 0, grows as US stocks are sold
        self._paper_positions: Dict[str, dict] = {}
        self._paper_orders: List[dict] = []

        # EUR/USD exchange rate (approximate, updated periodically)
        self._eur_usd_rate = 1.08  # 1 EUR = 1.08 USD (will be updated live)

    @property
    def _paper_balance(self) -> float:
        """Total paper balance in EUR equivalent (for compatibility)."""
        return self._paper_balance_eur + (self._paper_balance_usd / max(self._eur_usd_rate, 0.01))

    def _get_symbol_currency(self, symbol: str) -> str:
        """Determine if a symbol trades in USD or EUR."""
        eur_suffixes = [".MC", ".DE", ".PA", ".AS", ".MI", ".L", ".CO"]
        if any(symbol.upper().endswith(s) for s in eur_suffixes):
            return "EUR"
        return "USD"  # US stocks, crypto, and most others

    def _is_protected(self, symbol: str) -> bool:
        """Check if a symbol is in the protected positions list."""
        clean = symbol.upper().split(".")[0]
        for protected_sym in self.protected_positions:
            if protected_sym.upper() == clean:
                return True
        return False

    # ─────────────────────────────────────────────────────────────────────────
    # CONNECTION
    # ─────────────────────────────────────────────────────────────────────────

    def connect(self) -> bool:
        """Connect to DeGiro trading API."""
        if self.is_paper:
            logger.info("🧪 Running in PAPER TRADING mode")
            self._connected = True
            return True

        try:
            from degiro_connector.trading.api import API as TradingAPI
            from degiro_connector.trading.models.credentials import build_credentials

            credentials = build_credentials(
                override={
                    "username": self.cfg.credentials.username,
                    "password": self.cfg.credentials.password,
                    "int_account": self.cfg.credentials.int_account,
                    "totp_secret_key": self.cfg.credentials.totp_secret_key,
                }
            )

            self._trading_api = TradingAPI(credentials=credentials)
            self._trading_api.connect()
            session_id = self._trading_api.connection_storage.session_id

            if session_id:
                logger.info(f"✅ Connected to DeGiro (session: {session_id[:8]}...)")
                self._connected = True
                return True
            else:
                logger.error("Failed to get session ID from DeGiro")
                return False

        except Exception as e:
            logger.error(f"DeGiro connection failed: {e}")
            return False

    def disconnect(self):
        """Disconnect from DeGiro."""
        if self._trading_api:
            try:
                self._trading_api.logout()
            except Exception:
                pass
        self._connected = False

    def ensure_connected(self) -> bool:
        """Ensure connection is active, reconnect if needed."""
        if not self._connected:
            return self.connect()

        if self.is_paper:
            return True

        # Check if session is still valid
        try:
            self._trading_api.get_update()
            return True
        except Exception:
            logger.warning("Session expired, reconnecting...")
            return self.connect()

    # ─────────────────────────────────────────────────────────────────────────
    # PRODUCT SEARCH
    # ─────────────────────────────────────────────────────────────────────────

    def search_product(self, symbol: str) -> Optional[dict]:
        """Search for a product on DeGiro by symbol."""
        if self.is_paper:
            return {"id": f"PAPER_{symbol}", "symbol": symbol, "name": symbol}

        try:
            from degiro_connector.trading.models.product_search import \
                LookupRequest
            request = LookupRequest(
                search_text=symbol,
                limit=5,
                offset=0,
            )
            result = self._trading_api.product_search(request=request)
            if result and result.products:
                # Find best match
                for product in result.products:
                    if product.symbol and product.symbol.upper() == symbol.upper():
                        return {
                            "id": product.id,
                            "symbol": product.symbol,
                            "name": product.name,
                            "currency": product.currency,
                            "exchange": product.exchange_id,
                        }
                # Return first result if no exact match
                p = result.products[0]
                return {"id": p.id, "symbol": p.symbol, "name": p.name}
        except Exception as e:
            logger.error(f"Product search failed for {symbol}: {e}")

        return None

    # ─────────────────────────────────────────────────────────────────────────
    # ORDER EXECUTION
    # ─────────────────────────────────────────────────────────────────────────

    def execute_buy(self, symbol: str, quantity: int, price: float,
                    order_type: str = "LIMIT") -> OrderResult:
        """Execute a buy order."""
        now = datetime.now(timezone.utc).isoformat()

        # ── PROTECTED POSITION GUARD ──
        if self._is_protected(symbol):
            logger.warning(f"🛡️ BLOCKED: {symbol} is a PROTECTED position — no operations allowed")
            return OrderResult(
                success=False, symbol=symbol, action="BUY",
                message=f"BLOCKED: {symbol} is protected (existing position). Bot cannot trade this asset.",
                timestamp=now,
            )

        if self.is_paper:
            return self._paper_buy(symbol, quantity, price, order_type, now)

        return self._live_order(symbol, quantity, price, order_type, "buy", now)

    def execute_sell(self, symbol: str, quantity: int, price: float,
                     order_type: str = "LIMIT") -> OrderResult:
        """Execute a sell order."""
        now = datetime.now(timezone.utc).isoformat()

        # ── PROTECTED POSITION GUARD ──
        if self._is_protected(symbol):
            logger.warning(f"🛡️ BLOCKED: {symbol} is a PROTECTED position — no operations allowed")
            return OrderResult(
                success=False, symbol=symbol, action="SELL",
                message=f"BLOCKED: {symbol} is protected (existing position). Bot cannot trade this asset.",
                timestamp=now,
            )

        if self.is_paper:
            return self._paper_sell(symbol, quantity, price, order_type, now)

        return self._live_order(symbol, quantity, price, order_type, "sell", now)

    def _paper_buy(self, symbol, quantity, price, order_type, timestamp) -> OrderResult:
        """Paper trading buy execution with dual currency pools."""
        cost = quantity * price
        currency = self._get_symbol_currency(symbol)

        if currency == "USD":
            # Try USD pool first (no FX cost), then EUR pool (with FX cost)
            if cost <= self._paper_balance_usd:
                self._paper_balance_usd -= cost
                fx_note = "paid from USD pool (no FX cost)"
            else:
                # Need to convert EUR → USD
                usd_from_eur_pool = cost - self._paper_balance_usd
                eur_needed = usd_from_eur_pool / self._eur_usd_rate
                if eur_needed > self._paper_balance_eur:
                    total_avail = self._paper_balance_usd + (self._paper_balance_eur * self._eur_usd_rate)
                    return OrderResult(
                        success=False, symbol=symbol, action="BUY",
                        message=f"Insufficient funds: need ${cost:.2f} USD, have ${self._paper_balance_usd:.2f} USD + €{self._paper_balance_eur:.2f} EUR (=${total_avail:.2f} USD total)",
                        timestamp=timestamp, is_paper=True,
                    )
                self._paper_balance_usd = 0  # Use all remaining USD
                self._paper_balance_eur -= eur_needed
                fx_note = f"€{eur_needed:.2f} converted to ${usd_from_eur_pool:.2f} (FX cost applies)"
        else:
            # EUR stock — pay from EUR pool
            if cost > self._paper_balance_eur:
                return OrderResult(
                    success=False, symbol=symbol, action="BUY",
                    message=f"Insufficient EUR funds: need €{cost:.2f}, have €{self._paper_balance_eur:.2f}",
                    timestamp=timestamp, is_paper=True,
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
                "quantity": quantity,
                "avg_price": price,
                "side": "long",
                "currency": currency,
            }

        order_id = f"PAPER_BUY_{symbol}_{int(time.time())}"
        ccy = "$" if currency == "USD" else "€"
        result = OrderResult(
            success=True, order_id=order_id, symbol=symbol, action="BUY",
            quantity=quantity, price=price, order_type=order_type,
            status="FILLED", message=f"Paper order executed ({fx_note})",
            timestamp=timestamp, is_paper=True,
        )
        self.order_history.append(result)
        logger.info(f"📝 PAPER BUY: {quantity}x {symbol} @ {ccy}{price:.2f} ({fx_note})")
        logger.info(f"   💰 Balances: €{self._paper_balance_eur:.2f} EUR | ${self._paper_balance_usd:.2f} USD")
        return result

    def _paper_sell(self, symbol, quantity, price, order_type, timestamp) -> OrderResult:
        """Paper trading sell execution — proceeds stay in native currency."""
        if symbol not in self._paper_positions:
            return OrderResult(
                success=False, symbol=symbol, action="SELL",
                message=f"No paper position in {symbol}",
                timestamp=timestamp, is_paper=True,
            )

        pos = self._paper_positions[symbol]
        if pos["quantity"] < quantity:
            quantity = pos["quantity"]  # Sell what we have

        proceeds = quantity * price
        currency = pos.get("currency", self._get_symbol_currency(symbol))
        pnl = (price - pos["avg_price"]) * quantity

        # Proceeds stay in the stock's native currency — NO AutoFX
        if currency == "USD":
            self._paper_balance_usd += proceeds
        else:
            self._paper_balance_eur += proceeds

        pos["quantity"] -= quantity
        if pos["quantity"] <= 0:
            del self._paper_positions[symbol]

        ccy = "$" if currency == "USD" else "€"
        order_id = f"PAPER_SELL_{symbol}_{int(time.time())}"
        result = OrderResult(
            success=True, order_id=order_id, symbol=symbol, action="SELL",
            quantity=quantity, price=price, order_type=order_type,
            status="FILLED", message=f"Paper order executed (PnL: {ccy}{pnl:+.2f})",
            timestamp=timestamp, is_paper=True,
        )
        self.order_history.append(result)
        logger.info(f"📝 PAPER SELL: {quantity}x {symbol} @ {ccy}{price:.2f} (PnL: {ccy}{pnl:+.2f})")
        logger.info(f"   💰 Balances: €{self._paper_balance_eur:.2f} EUR | ${self._paper_balance_usd:.2f} USD")
        return result

    def _live_order(self, symbol, quantity, price, order_type, side, timestamp) -> OrderResult:
        """Execute a live order on DeGiro."""
        if not self.ensure_connected():
            return OrderResult(
                success=False, symbol=symbol, action=side.upper(),
                message="Not connected to DeGiro", timestamp=timestamp,
            )

        try:
            product = self.search_product(symbol)
            if not product:
                return OrderResult(
                    success=False, symbol=symbol, action=side.upper(),
                    message=f"Product not found: {symbol}", timestamp=timestamp,
                )

            from degiro_connector.trading.models.order import Order

            # Map order type
            order_type_map = {
                "MARKET": Order.OrderType.MARKET,
                "LIMIT": Order.OrderType.LIMIT,
                "STOPLIMIT": Order.OrderType.STOPLIMIT,
                "STOPLOSS": Order.OrderType.STOPLOSS,
            }

            action_map = {
                "buy": Order.Action.BUY,
                "sell": Order.Action.SELL,
            }

            order = Order(
                action=action_map[side],
                order_type=order_type_map.get(order_type, Order.OrderType.LIMIT),
                price=price if order_type != "MARKET" else None,
                product_id=product["id"],
                size=quantity,
                time_type=Order.TimeType.GOOD_TILL_DAY,
            )

            # Check order first
            checking_response = self._trading_api.check_order(order=order)
            if checking_response:
                confirmation_id = checking_response.confirmation_id
                # Confirm the order
                order_response = self._trading_api.confirm_order(
                    confirmation_id=confirmation_id, order=order
                )

                result = OrderResult(
                    success=True,
                    order_id=str(order_response) if order_response else None,
                    symbol=symbol, action=side.upper(),
                    quantity=quantity, price=price,
                    order_type=order_type, status="SUBMITTED",
                    message="Order submitted to DeGiro",
                    timestamp=timestamp, is_paper=False,
                )
                self.order_history.append(result)
                logger.info(f"🔴 LIVE {side.upper()}: {quantity}x {symbol} @ ${price:.2f}")
                return result

        except Exception as e:
            logger.error(f"Live order failed: {e}")
            return OrderResult(
                success=False, symbol=symbol, action=side.upper(),
                message=f"Order error: {str(e)}", timestamp=timestamp,
            )

        return OrderResult(
            success=False, symbol=symbol, action=side.upper(),
            message="Order check failed", timestamp=timestamp,
        )

    # ─────────────────────────────────────────────────────────────────────────
    # PORTFOLIO QUERY
    # ─────────────────────────────────────────────────────────────────────────

    def get_portfolio(self) -> dict:
        """Get current portfolio from DeGiro or paper state."""
        if self.is_paper:
            positions_value = sum(
                p["quantity"] * p["avg_price"] for p in self._paper_positions.values()
            )
            total_eur_equivalent = self._paper_balance_eur + \
                (self._paper_balance_usd / max(self._eur_usd_rate, 0.01)) + \
                positions_value  # Simplified — positions mixed currency
            return {
                "mode": "paper",
                "cash_eur": round(self._paper_balance_eur, 2),
                "cash_usd": round(self._paper_balance_usd, 2),
                "cash_total_eur_equiv": round(self._paper_balance, 2),
                "positions_value": round(positions_value, 2),
                "total_value_eur_equiv": round(total_eur_equivalent, 2),
                "eur_usd_rate": self._eur_usd_rate,
                "positions": {
                    sym: {
                        "quantity": p["quantity"],
                        "avg_price": p["avg_price"],
                        "currency": p.get("currency", "USD"),
                        "current_value": p["quantity"] * p["avg_price"],
                    }
                    for sym, p in self._paper_positions.items()
                },
            }

        try:
            update = self._trading_api.get_update(
                request_list=[
                    {"option": "portfolio", "last_updated": 0},
                    {"option": "totalPortfolio", "last_updated": 0},
                ],
            )
            return {"mode": "live", "data": str(update)}
        except Exception as e:
            logger.error(f"Portfolio query failed: {e}")
            return {"mode": "live", "error": str(e)}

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
