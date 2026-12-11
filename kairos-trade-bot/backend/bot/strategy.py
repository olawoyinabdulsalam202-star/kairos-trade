"""Signal scoring.

Phase 1 uses transparent rules (long-only trend pullback/breakout). The scorer
interface is deliberately small so an ML model can replace it in a later phase:
anything with `score(symbol, df) -> Signal` works.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from .indicators import atr, ema, rsi


@dataclass
class Signal:
    symbol: str
    score: int
    price: float
    reasons: list[str] = field(default_factory=list)
    trend_confirmed: bool = False


class RuleScorer:
    name = "rules-v1"

    def score(self, symbol: str, df: pd.DataFrame) -> Signal:
        price = float(df["close"].iloc[-1]) if len(df) else 0.0
        if len(df) < 60:
            return Signal(symbol, 0, price, ["not enough candles"])

        c = df["close"]
        e20, e50 = ema(c, 20), ema(c, 50)
        # The score is a readable 0-100 market-quality measure. Start above zero
        # so a missing trend condition does not mask every other indicator.
        # Engine still requires trend_confirmed before it can open a normal trade.
        pts, why = 40, []

        trend_confirmed = bool(e20.iloc[-1] > e50.iloc[-1] and price > e20.iloc[-1])
        if trend_confirmed:
            pts += 20
            why.append("uptrend: price above EMA20 above EMA50")
        else:
            pts -= 10
            why.append("trend not confirmed; entry blocked")

        if e50.iloc[-1] > e50.iloc[-6]:
            pts += 10
            why.append("EMA50 rising")
        else:
            pts -= 5
            why.append("EMA50 falling")

        r = float(rsi(c).iloc[-1])
        if r < 45:
            rsi_points = round(-10 + (r / 45) * 5)
            rsi_label = "weak momentum"
        elif r < 50:
            rsi_points = round(-10 + (r - 45) * 2)
            rsi_label = "recovering"
        elif r <= 68:
            rsi_points = round((r - 50) * 0.5)
            rsi_label = "healthy momentum"
        elif r <= 70:
            rsi_points = round(9 - (r - 68) * 2)
            rsi_label = "near overbought"
        else:
            rsi_points = round(5 - min(15, r - 70))
            rsi_label = "overbought"
        pts += rsi_points
        why.append(f"RSI {r:.0f} {rsi_label} ({rsi_points:+d})")

        prior_close = float(c.iloc[-4])
        momentum_pct = (price / prior_close - 1) * 100 if prior_close else 0.0
        momentum_points = max(-10, min(10, round(momentum_pct * 10)))
        pts += momentum_points
        why.append(f"3-candle momentum {momentum_pct:+.2f}% ({momentum_points:+d})")

        if price > float(df["high"].iloc[-21:-1].max()):
            pts += 10
            why.append("breakout above 20-candle high")

        vol_avg = float(df["volume"].iloc[-21:-1].mean())
        if vol_avg > 0 and float(df["volume"].iloc[-1]) > 1.2 * vol_avg:
            pts += 5
            why.append("volume above average")

        atr_pct = float(atr(df).iloc[-1]) / price * 100
        if 0.2 <= atr_pct <= 3.0:
            pts += 5
            why.append(f"volatility normal ({atr_pct:.2f}%)")
        else:
            pts -= 10
            why.append(f"volatility outside safe range ({atr_pct:.2f}%)")

        return Signal(symbol, max(0, min(100, int(pts))), price, why, trend_confirmed)
