from __future__ import annotations

from .config import Config


class RiskManager:
    """All the rules that keep the bot alive. Keep this file boring and strict."""

    def __init__(self, cfg: Config):
        self.cfg = cfg

    def levels(self, entry: float) -> tuple[float, float]:
        sl = entry * (1 - self.cfg.stop_loss_pct / 100)
        tp = entry * (1 + self.cfg.take_profit_pct / 100)
        return sl, tp

    def position_size(self, equity: float, free_quote: float, price: float) -> float:
        """Base-currency quantity. Risks risk_per_trade_pct of equity if the stop is hit,
        capped by max_position_pct of equity and by the cash actually available."""
        if equity <= 0 or price <= 0:
            return 0.0
        risk_amount = equity * self.cfg.risk_per_trade_pct / 100
        by_risk = risk_amount / (price * self.cfg.stop_loss_pct / 100)
        by_cap = equity * self.cfg.max_position_pct / 100 / price
        by_cash = free_quote * 0.98 / price
        return max(0.0, min(by_risk, by_cap, by_cash))

    def can_open(self, open_count: int) -> tuple[bool, str]:
        if open_count >= self.cfg.max_open_trades:
            return False, "max open trades reached"
        return True, ""

    def check_exit(self, pos, price: float) -> str | None:
        if price <= pos.stop_loss:
            return "stop-loss hit"
        if price >= pos.take_profit:
            return "take-profit hit"
        return None

    def daily_limit_hit(self, pnl_today: float) -> bool:
        return pnl_today <= -self.cfg.daily_loss_limit
