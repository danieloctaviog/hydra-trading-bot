"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  HYDRA — Risk Management Engine                                             ║
║  Position Sizing, Stop Losses, Circuit Breakers, Portfolio Risk Control     ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

import logging
from datetime import datetime, timezone, timedelta
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("hydra.risk")


@dataclass
class Position:
    """An open position in the portfolio."""
    symbol: str
    entry_price: float
    current_price: float
    quantity: float
    side: str                # 'long' or 'short'
    entry_time: str
    stop_loss: float
    take_profit_levels: List[dict] = field(default_factory=list)
    sector: str = "unknown"
    region: str = "unknown"
    pnl_pct: float = 0.0
    pnl_absolute: float = 0.0
    trailing_stop: Optional[float] = None
    highest_price: float = 0.0  # For trailing stop


@dataclass
class PortfolioState:
    """Current portfolio state."""
    total_value: float
    cash: float
    positions: List[Position] = field(default_factory=list)
    daily_pnl_pct: float = 0.0
    weekly_pnl_pct: float = 0.0
    monthly_pnl_pct: float = 0.0
    sector_exposure: Dict[str, float] = field(default_factory=dict)
    region_exposure: Dict[str, float] = field(default_factory=dict)
    total_exposure_pct: float = 0.0


@dataclass
class RiskDecision:
    """Risk manager's decision on a proposed trade."""
    approved: bool
    adjusted_size_pct: float
    adjusted_stop_loss: float
    reasons: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    circuit_breaker_active: bool = False


class RiskManager:
    """
    Risk management engine.
    Acts as the FINAL GATE before any trade execution.
    """

    def __init__(self, config):
        self.cfg = config.risk
        self.portfolio = PortfolioState(
            total_value=config.execution.paper_initial_balance,
            cash=config.execution.paper_initial_balance,
        )
        self.trade_log: List[dict] = []
        self.daily_start_value: float = self.portfolio.total_value
        self.weekly_start_value: float = self.portfolio.total_value
        self.monthly_start_value: float = self.portfolio.total_value
        self.circuit_breaker_until: Optional[datetime] = None
        self.consecutive_losses: int = 0

    def evaluate_trade(self, signal) -> RiskDecision:
        """
        Evaluate a trade signal against all risk constraints.
        Returns an approved/rejected decision with adjustments.
        """
        reasons = []
        warnings = []

        # ── Circuit Breaker Check ──
        if self.circuit_breaker_until:
            if datetime.now(timezone.utc) < self.circuit_breaker_until:
                return RiskDecision(
                    approved=False, adjusted_size_pct=0, adjusted_stop_loss=0,
                    reasons=["Circuit breaker active — trading paused"],
                    circuit_breaker_active=True,
                )
            else:
                self.circuit_breaker_until = None

        # ── Drawdown Checks (only trigger on LOSSES, not gains) ──────────
        daily_dd = self._calculate_drawdown("daily")
        weekly_dd = self._calculate_drawdown("weekly")
        monthly_dd = self._calculate_drawdown("monthly")

        # Circuit breaker: only activate on actual losses (negative values)
        # abs() was wrong — a +16% day should NOT trigger the circuit breaker
        if daily_dd < -self.cfg.max_daily_drawdown_pct:
            self._activate_circuit_breaker("Daily drawdown limit exceeded")
            return RiskDecision(
                approved=False, adjusted_size_pct=0, adjusted_stop_loss=0,
                reasons=[f"CIRCUIT BREAKER: Daily drawdown {daily_dd:.1%} exceeds -{self.cfg.max_daily_drawdown_pct:.1%}"],
                circuit_breaker_active=True,
            )

        if weekly_dd < -self.cfg.max_weekly_drawdown_pct:
            warnings.append(f"Weekly drawdown at {weekly_dd:.1%} — reducing exposure")
            size_multiplier = 0.5
        elif monthly_dd < -self.cfg.max_monthly_drawdown_pct:
            warnings.append(f"Monthly drawdown at {monthly_dd:.1%} — emergency mode")
            size_multiplier = 0.25
        else:
            size_multiplier = 1.0

        # ── Cash Reserve Check ──
        cash_pct = self.portfolio.cash / max(self.portfolio.total_value, 1)
        if cash_pct < self.cfg.min_cash_reserve_pct:
            return RiskDecision(
                approved=False, adjusted_size_pct=0, adjusted_stop_loss=0,
                reasons=[f"Cash reserve too low: {cash_pct:.1%} < {self.cfg.min_cash_reserve_pct:.1%}"],
            )

        # ── Max Open Positions ──
        if len(self.portfolio.positions) >= self.cfg.max_open_positions:
            return RiskDecision(
                approved=False, adjusted_size_pct=0, adjusted_stop_loss=0,
                reasons=[f"Max positions reached: {len(self.portfolio.positions)}/{self.cfg.max_open_positions}"],
            )

        # ── Duplicate Position Check ──────────────────────────────────────────
        # Prevent runaway accumulation in a single symbol across cycles.
        existing = [p for p in self.portfolio.positions if p.symbol == signal.symbol]
        if existing:
            existing_value = sum(p.quantity * p.current_price for p in existing)
            portfolio_value = max(self.portfolio.total_value, 1)
            existing_pct = existing_value / portfolio_value

            # Hard block: symbol already at or above max single position size
            if existing_pct >= self.cfg.max_single_position_pct * 0.80:
                return RiskDecision(
                    approved=False, adjusted_size_pct=0, adjusted_stop_loss=0,
                    reasons=[
                        f"{signal.symbol} already {existing_pct:.1%} of portfolio "
                        f"(max {self.cfg.max_single_position_pct:.0%}) — no pyramiding"
                    ],
                )
            # Soft warning: allow one add-on but halve the size
            warnings.append(
                f"Adding to {signal.symbol} ({existing_pct:.1%} current exposure)"
            )
            size_multiplier *= 0.5

        # ── Sector Exposure Check ──
        # (simplified — in production, map symbols to sectors)
        sector = getattr(signal, 'sector', 'tech')
        sector_exp = self.portfolio.sector_exposure.get(sector, 0)
        if sector_exp > self.cfg.max_sector_exposure_pct:
            warnings.append(f"Sector {sector} exposure at {sector_exp:.1%}")
            size_multiplier *= 0.5

        # ── Position Size Calculation ──
        requested_size = signal.position_size_pct
        adjusted_size = requested_size * size_multiplier

        # Cap at max single position
        adjusted_size = min(adjusted_size, self.cfg.max_single_position_pct)

        # Risk per trade check
        if signal.stop_loss and signal.entry_price:
            risk_per_share = abs(signal.entry_price - signal.stop_loss)
            risk_pct = risk_per_share / signal.entry_price
            max_risk_size = self.cfg.max_risk_per_trade_pct / max(risk_pct, 0.001)
            adjusted_size = min(adjusted_size, max_risk_size)

        # ── Stop Loss Adjustment ──
        adjusted_stop = signal.stop_loss
        if signal.entry_price and signal.stop_loss:
            stop_distance_pct = abs(signal.entry_price - signal.stop_loss) / signal.entry_price
            if stop_distance_pct > self.cfg.wide_stop_loss_pct:
                # Stop is too wide — tighten it
                if signal.action.value in ("STRONG_BUY", "BUY"):
                    adjusted_stop = signal.entry_price * (1 - self.cfg.wide_stop_loss_pct)
                else:
                    adjusted_stop = signal.entry_price * (1 + self.cfg.wide_stop_loss_pct)
                warnings.append(f"Stop loss tightened from {signal.stop_loss:.2f} to {adjusted_stop:.2f}")

        # ── Consecutive Loss Check ──
        if self.consecutive_losses >= 5:
            warnings.append(f"Consecutive losses: {self.consecutive_losses}. Reducing size.")
            adjusted_size *= 0.5

        # ── Final Decision ──
        if adjusted_size < 0.005:  # Less than 0.5% — not worth it
            return RiskDecision(
                approved=False, adjusted_size_pct=0, adjusted_stop_loss=0,
                reasons=["Position size too small after risk adjustments"],
                warnings=warnings,
            )

        reasons.append(f"Approved: {adjusted_size:.2%} of portfolio")
        if size_multiplier < 1.0:
            reasons.append(f"Size reduced by {(1-size_multiplier)*100:.0f}% due to risk constraints")

        return RiskDecision(
            approved=True,
            adjusted_size_pct=adjusted_size,
            adjusted_stop_loss=adjusted_stop,
            reasons=reasons,
            warnings=warnings,
        )

    def _calculate_drawdown(self, period: str) -> float:
        """Calculate drawdown for a given period."""
        current = self.portfolio.total_value
        if period == "daily":
            start = self.daily_start_value
        elif period == "weekly":
            start = self.weekly_start_value
        else:
            start = self.monthly_start_value

        if start == 0:
            return 0
        return (current - start) / start

    def _activate_circuit_breaker(self, reason: str):
        """Activate circuit breaker — stop all trading."""
        cooldown = self.cfg.cooldown_after_breaker_minutes
        self.circuit_breaker_until = datetime.now(timezone.utc) + timedelta(minutes=cooldown)
        logger.critical(f"CIRCUIT BREAKER ACTIVATED: {reason}. Trading paused until {self.circuit_breaker_until}")

    def update_positions(self, price_updates: Dict[str, float]):
        """Update all position prices and check stop losses."""
        actions = []
        for pos in self.portfolio.positions:
            if pos.symbol in price_updates:
                pos.current_price = price_updates[pos.symbol]

                # Update PnL
                if pos.side == "long":
                    pos.pnl_pct = (pos.current_price - pos.entry_price) / pos.entry_price
                else:
                    pos.pnl_pct = (pos.entry_price - pos.current_price) / pos.entry_price
                pos.pnl_absolute = pos.pnl_pct * pos.quantity * pos.entry_price

                # Progressive trailing stop — tightens automatically as gains grow
                if pos.side == "long":
                    pos.highest_price = max(pos.highest_price, pos.current_price)
                    if pos.trailing_stop is None:
                        pos.trailing_stop = pos.stop_loss
                    # Pick trail % from schedule based on current unrealized gain
                    current_gain = (pos.current_price - pos.entry_price) / max(pos.entry_price, 1)
                    trail_pct = self.cfg.default_stop_loss_pct  # default 7%
                    schedule = getattr(self.cfg, 'trailing_schedule', [])
                    for tier in sorted(schedule, key=lambda x: x['gain_pct'], reverse=True):
                        if current_gain >= tier['gain_pct']:
                            trail_pct = tier['trail_pct']
                            break
                    new_trail = pos.highest_price * (1 - trail_pct)
                    pos.trailing_stop = max(pos.trailing_stop, new_trail)

                    # Check stop loss
                    if pos.current_price <= pos.trailing_stop:
                        actions.append({"action": "close", "symbol": pos.symbol, "reason": "trailing_stop"})
                else:
                    # Short position trailing stop
                    if pos.current_price >= pos.stop_loss:
                        actions.append({"action": "close", "symbol": pos.symbol, "reason": "stop_loss"})

                # Check take profit levels
                for tp in pos.take_profit_levels:
                    if not tp.get("triggered", False):
                        hit = False
                        if pos.side == "long" and pos.current_price >= tp["price"]:
                            hit = True
                        elif pos.side == "short" and pos.current_price <= tp["price"]:
                            hit = True

                        if hit:
                            # Small positions (< 10 units): sell ALL at first TP hit
                            # because fractional shares aren't possible on DeGiro
                            if pos.quantity < 10:
                                actions.append({
                                    "action": "close",
                                    "symbol": pos.symbol,
                                    "reason": f"take_profit_{tp['pct']*100:.0f}% (full close, small position)",
                                })
                                # Mark all TPs as triggered so we don't double-fire
                                for t in pos.take_profit_levels:
                                    t["triggered"] = True
                                break  # Exit TP loop, position will be fully closed
                            else:
                                qty_to_sell = max(1, int(pos.quantity * tp["sell_fraction"]))
                                actions.append({
                                    "action": "partial_close",
                                    "symbol": pos.symbol,
                                    "quantity": qty_to_sell,
                                    "fraction": tp["sell_fraction"],
                                    "reason": f"take_profit_{tp['pct']*100:.0f}%",
                                })
                                tp["triggered"] = True
                                # Move stop to break-even on remaining shares
                                be_stop = pos.entry_price * 1.001
                                if not pos.trailing_stop or pos.trailing_stop < be_stop:
                                    pos.trailing_stop = be_stop

        # Update portfolio totals
        self._recalculate_portfolio()

        return actions

    def _recalculate_portfolio(self):
        """Recalculate portfolio total value and exposures."""
        positions_value = sum(
            p.current_price * p.quantity for p in self.portfolio.positions
        )
        self.portfolio.total_value = self.portfolio.cash + positions_value
        self.portfolio.total_exposure_pct = positions_value / max(self.portfolio.total_value, 1)

        # Sector exposure
        self.portfolio.sector_exposure = {}
        for p in self.portfolio.positions:
            val = p.current_price * p.quantity / max(self.portfolio.total_value, 1)
            self.portfolio.sector_exposure[p.sector] = \
                self.portfolio.sector_exposure.get(p.sector, 0) + val

    def record_trade(self, symbol: str, action: str, price: float,
                     quantity: float, pnl: float = 0):
        """Record a completed trade."""
        self.trade_log.append({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "symbol": symbol,
            "action": action,
            "price": price,
            "quantity": quantity,
            "pnl": pnl,
        })

        if pnl < 0:
            self.consecutive_losses += 1
        elif pnl > 0:
            self.consecutive_losses = 0

    def get_portfolio_summary(self) -> dict:
        """Get current portfolio summary."""
        return {
            "total_value": round(self.portfolio.total_value, 2),
            "cash": round(self.portfolio.cash, 2),
            "positions_count": len(self.portfolio.positions),
            "total_exposure_pct": round(self.portfolio.total_exposure_pct * 100, 2),
            "daily_pnl_pct": round(self._calculate_drawdown("daily") * 100, 2),
            "weekly_pnl_pct": round(self._calculate_drawdown("weekly") * 100, 2),
            "monthly_pnl_pct": round(self._calculate_drawdown("monthly") * 100, 2),
            "circuit_breaker": self.circuit_breaker_until is not None,
            "consecutive_losses": self.consecutive_losses,
            "positions": [
                {
                    "symbol": p.symbol,
                    "side": p.side,
                    "entry_price": p.entry_price,
                    "current_price": p.current_price,
                    "quantity": p.quantity,
                    "pnl_pct": round(p.pnl_pct * 100, 2),
                    "stop_loss": p.stop_loss,
                    "trailing_stop": p.trailing_stop,
                }
                for p in self.portfolio.positions
            ],
        }
