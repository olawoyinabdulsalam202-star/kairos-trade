import numpy as np
import pandas as pd
import pytest

from bot.alerts import Alerts
from bot.config import Config
from bot.engine import DAILY, MANUAL, Engine, Position
from bot.exchange import PaperExchange, SyntheticFeed
from bot.indicators import rsi
from bot.risk import RiskManager
from bot.store import JsonlStore
from bot.strategy import RuleScorer, Signal


def make_cfg(tmp_path, **kw):
    return Config(data_dir=tmp_path, **kw)


def make_engine(tmp_path, seed=7, **kw):
    cfg = make_cfg(tmp_path, **kw)
    feed = SyntheticFeed(cfg.symbols, total=1500, seed=seed)
    ex = PaperExchange(cfg, feed)
    eng = Engine(cfg, ex, RuleScorer(), RiskManager(cfg), JsonlStore(tmp_path), Alerts(), clock=feed.now)
    return cfg, feed, ex, eng


# ---------- config ----------
def test_live_mode_is_rejected():
    with pytest.raises(ValueError):
        Config(mode="live").validate()


def test_demo_needs_keys():
    with pytest.raises(ValueError):
        Config(mode="demo").validate()


# ---------- risk ----------
def test_levels_and_exit(tmp_path):
    r = RiskManager(make_cfg(tmp_path, stop_loss_pct=2, take_profit_pct=4))
    sl, tp = r.levels(100)
    assert sl == pytest.approx(98) and tp == pytest.approx(104)
    pos = Position("x", "BTC/USDT", 1, 100, sl, tp, "t", 80)
    assert r.check_exit(pos, 97.9) == "stop-loss hit"
    assert r.check_exit(pos, 104.1) == "take-profit hit"
    assert r.check_exit(pos, 101) is None


def test_position_size_respects_caps(tmp_path):
    r = RiskManager(make_cfg(tmp_path, risk_per_trade_pct=1, stop_loss_pct=1.5, max_position_pct=20))
    qty = r.position_size(equity=10000, free_quote=10000, price=100)
    assert qty * 100 == pytest.approx(2000)  # capped at 20% of equity
    qty = r.position_size(equity=10000, free_quote=500, price=100)
    assert qty * 100 <= 500  # cannot spend more cash than we have
    assert r.position_size(0, 0, 100) == 0


def test_daily_limit(tmp_path):
    r = RiskManager(make_cfg(tmp_path, daily_loss_limit=300))
    assert not r.daily_limit_hit(-299)
    assert r.daily_limit_hit(-300)


# ---------- strategy ----------
def _df(prices, vol=10.0):
    p = pd.Series(prices)
    return pd.DataFrame({"ts": range(len(p)), "open": p, "high": p * 1.001, "low": p * 0.999,
                         "close": p, "volume": vol})


def test_downtrend_has_nonzero_score_but_cannot_trade():
    signal = RuleScorer().score("BTC/USDT", _df(np.linspace(200, 100, 120)))
    assert 0 < signal.score < 70
    assert not signal.trend_confirmed


def test_confirmed_uptrend_can_reach_trade_threshold():
    signal = RuleScorer().score("BTC/USDT", _df(np.linspace(100, 130, 120)))
    assert signal.trend_confirmed
    assert signal.score >= 70


def test_short_history_scores_zero():
    assert RuleScorer().score("BTC/USDT", _df([100] * 20)).score == 0


def test_score_is_bounded():
    rng = np.random.default_rng(1)
    for _ in range(30):
        prices = 100 * np.cumprod(1 + 0.002 + 0.004 * rng.standard_normal(150))
        s = RuleScorer().score("BTC/USDT", _df(prices)).score
        assert 0 <= s <= 100


def test_rsi_flat_and_rising():
    assert rsi(pd.Series([100.0] * 30)).iloc[-1] == 50
    assert rsi(pd.Series(np.linspace(100, 130, 30))).iloc[-1] == 100


# ---------- engine ----------
def test_simulation_runs_and_accounting_balances(tmp_path):
    cfg, feed, ex, eng = make_engine(tmp_path, min_score=60)
    start = ex.fetch_free("USDT")
    for _ in range(1000):
        eng.step()
        feed.step()
    for pos in list(eng.positions.values()):
        eng._close(pos, "test end")
    pnl = sum(t["pnl"] for t in eng.history)
    assert ex.fetch_free("USDT") - start == pytest.approx(pnl, rel=1e-6, abs=1e-6)
    for t in eng.history:
        assert t["stop_loss"] < t["entry"] < t["take_profit"]
        assert t["exit_reason"]


def test_open_positions_always_have_stops_and_limits_hold(tmp_path):
    cfg, feed, ex, eng = make_engine(tmp_path, min_score=50, max_open_trades=2)
    for _ in range(800):
        eng.step()
        feed.step()
        assert len(eng.positions) <= 2
        for p in eng.positions.values():
            assert p.stop_loss < p.entry < p.take_profit


def test_stop_file_closes_everything_and_blocks_entries(tmp_path):
    cfg, feed, ex, eng = make_engine(tmp_path, min_score=40)
    for _ in range(600):
        eng.step()
        feed.step()
        if eng.positions:
            break
    assert eng.positions, "expected at least one open trade"
    (tmp_path / "STOP").write_text("")
    eng.step()
    assert eng.halt_reason == MANUAL and not eng.positions
    for _ in range(50):
        eng.step()
        feed.step()
    assert not eng.positions
    (tmp_path / "STOP").unlink()
    eng.step()
    assert eng.halt_reason is None


def test_daily_cap_halts_and_resets_next_day(tmp_path):
    cfg, feed, ex, eng = make_engine(tmp_path, daily_loss_limit=100)
    eng.realized_today = -500
    eng.step()
    assert eng.halt_reason == DAILY
    feed.idx += 96 * 2  # jump two simulated days
    eng.step()
    assert eng.halt_reason is None and eng.realized_today == 0


def test_state_survives_restart(tmp_path):
    cfg, feed, ex, eng = make_engine(tmp_path, min_score=40)
    for _ in range(600):
        eng.step()
        feed.step()
        if eng.positions:
            break
    assert eng.positions
    syms = set(eng.positions)
    eng2 = Engine(cfg, ex, RuleScorer(), RiskManager(cfg), JsonlStore(tmp_path), Alerts(), clock=feed.now)
    assert set(eng2.positions) == syms
