import numpy as np
import pandas as pd

from bot.strategy import RuleScorer


def test_unconfirmed_trend_still_scores_other_market_indicators():
    rng = np.random.default_rng(5)
    close = 100 * np.cumprod(1 + 0.0003 + 0.003 * rng.standard_normal(120))
    candles = pd.DataFrame({
        "ts": range(120), "open": close, "high": close * 1.002,
        "low": close * 0.998, "close": close,
        "volume": rng.lognormal(3, 0.5, 120),
    })
    signal = RuleScorer().score("BTC/USDT", candles)
    assert 0 < signal.score < 70
    assert not signal.trend_confirmed
    assert "trend not confirmed; entry blocked" in signal.reasons
    assert any(reason.startswith("RSI ") for reason in signal.reasons)
    assert any(reason.startswith("3-candle momentum ") for reason in signal.reasons)

    moved = candles.copy()
    for offset, multiplier in enumerate((1.001, 1.003, 1.005), start=len(moved) - 3):
        moved.loc[offset, "close"] *= multiplier
        moved.loc[offset, "high"] = max(moved.loc[offset, "high"], moved.loc[offset, "close"] * 1.001)
    moved_signal = RuleScorer().score("BTC/USDT", moved)
    assert moved_signal.score != signal.score
