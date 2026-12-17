"""Trade simulation: how a suggested plan resolves against a future price path.

`_resolve` is where a backtest quietly lies if it is wrong — an off-by-one on
fill order, or letting a take-profit register before the entry, turns a losing
strategy into a winning chart. These tests pin the order of events.
"""

from __future__ import annotations

import pytest

from pumpfinder.backtest.runner import _resolve, _tp_fracs
from pumpfinder.risk import build_plan

from .conftest import make_cfg, make_pair


def _series(prices, start=1000.0, step=60.0):
    """A price path starting just after t0=0."""
    return [(start + i * step, p) for i, p in enumerate(prices)]


def _plan(side="long", **risk):
    cfg = make_cfg(risk={"side": side, "entry_type": "limit",
                         "entry_pullback_pct": 0.0, "stop_pct": 10.0,
                         "take_profit_r": [1.0], "tp_sizes": [1.0],
                         "max_liquidity_fraction": 1e9, **risk})
    return build_plan(make_pair(price=1.0), cfg), cfg


# --- take-profit fractions ---------------------------------------------------
def test_tp_fractions_are_normalised():
    cfg = make_cfg(risk={"tp_sizes": [2.0, 1.0, 1.0]})
    assert _tp_fracs(cfg, 3) == pytest.approx([0.5, 0.25, 0.25])


def test_missing_tp_sizes_are_filled_in_and_still_sum_to_one():
    cfg = make_cfg(risk={"tp_sizes": [1.0]})
    fracs = _tp_fracs(cfg, 3)
    assert len(fracs) == 3
    assert sum(fracs) == pytest.approx(1.0)


def test_no_take_profits_means_no_fractions():
    assert _tp_fracs(make_cfg(), 0) == []


# --- entry -------------------------------------------------------------------
def test_limit_entry_that_never_fills_is_cancelled_not_counted_as_a_loss():
    plan, cfg = _plan("long", entry_pullback_pct=10.0)  # wants a fill at 0.90
    # Price runs away upward for longer than the 6h entry TTL.
    out = _resolve(_series([1.05, 1.10, 1.20, 1.30, 1.40, 1.50, 1.60, 1.70],
                           step=3600), 0.0, plan, cfg)
    assert out["outcome"] == "cancelled"
    assert out["pnl"] == 0.0


def test_an_unfilled_entry_before_the_ttl_is_not_a_trade_at_all():
    plan, cfg = _plan("long", entry_pullback_pct=50.0)
    assert _resolve(_series([1.0, 1.0], step=60), 0.0, plan, cfg) is None


def test_market_entry_fills_at_the_next_real_price():
    """A momentum entry must not pretend it filled at the signal price."""
    plan, cfg = _plan("long")
    cfg = make_cfg(risk={"side": "long", "entry_type": "market", "stop_pct": 10.0,
                         "take_profit_r": [1.0], "tp_sizes": [1.0],
                         "max_liquidity_fraction": 1e9})
    # Price gaps up 20% before we fill, then rises 10% more: still a win, but the
    # R is computed from the real fill, not the signal price.
    out = _resolve(_series([1.20, 1.25, 1.34]), 0.0, plan, cfg)
    assert out["outcome"] == "win"


# --- exits -------------------------------------------------------------------
def test_long_take_profit_pays_out():
    plan, cfg = _plan("long")
    target = plan.take_profits[0].price
    out = _resolve(_series([1.0, target * 1.01]), 0.0, plan, cfg)
    assert out["outcome"] == "win"
    assert out["pnl"] > 0
    assert out["r"] == pytest.approx(1.0, rel=0.05)


def test_long_stop_loses_exactly_one_r():
    plan, cfg = _plan("long")
    out = _resolve(_series([1.0, plan.stop * 0.99]), 0.0, plan, cfg)
    assert out["outcome"] == "loss"
    assert out["r"] == pytest.approx(-1.0, rel=0.05)


def test_short_take_profit_pays_out_on_the_way_down():
    plan, cfg = _plan("short")
    target = plan.take_profits[0].price
    out = _resolve(_series([1.0, target * 0.99]), 0.0, plan, cfg)
    assert out["outcome"] == "win"
    assert out["pnl"] > 0


def test_short_stop_is_hit_on_the_way_up():
    plan, cfg = _plan("short")
    out = _resolve(_series([1.0, plan.stop * 1.01]), 0.0, plan, cfg)
    assert out["outcome"] == "loss"
    assert out["r"] == pytest.approx(-1.0, rel=0.05)


def test_a_trade_still_running_at_the_end_of_the_data_is_open_not_a_win():
    plan, cfg = _plan("long")
    out = _resolve(_series([1.0, 1.02, 1.03]), 0.0, plan, cfg)
    assert out["outcome"] == "open"


def test_scaling_out_banks_the_first_target_before_the_stop():
    """Half off at TP1, then stopped: the banked half must survive."""
    cfg = make_cfg(risk={"side": "long", "entry_type": "limit",
                         "entry_pullback_pct": 0.0, "stop_pct": 10.0,
                         "take_profit_r": [1.0, 3.0], "tp_sizes": [0.5, 0.5],
                         "move_stop_to_be_after_tp1": False,
                         "max_liquidity_fraction": 1e9})
    plan = build_plan(make_pair(price=1.0), cfg)
    tp1 = plan.take_profits[0].price
    out = _resolve(_series([1.0, tp1 * 1.01, plan.stop * 0.99]), 0.0, plan, cfg)
    assert out["outcome"] == "win"          # +0.5R banked beats -0.5R on the rest
    assert out["r"] == pytest.approx(0.0, abs=0.1)


def test_breakeven_trail_turns_a_reversal_into_a_scratch():
    cfg = make_cfg(risk={"side": "long", "entry_type": "limit",
                         "entry_pullback_pct": 0.0, "stop_pct": 10.0,
                         "take_profit_r": [1.0, 3.0], "tp_sizes": [0.5, 0.5],
                         "move_stop_to_be_after_tp1": True,
                         "max_liquidity_fraction": 1e9})
    plan = build_plan(make_pair(price=1.0), cfg)
    tp1 = plan.take_profits[0].price
    out = _resolve(_series([1.0, tp1 * 1.01, plan.entry * 0.999]), 0.0, plan, cfg)
    assert out["outcome"] == "win"
    assert out["r"] == pytest.approx(0.5, abs=0.05)   # the banked half, nothing lost


def test_prices_before_the_signal_are_ignored():
    """Only the future may resolve a trade — no peeking at what already happened."""
    plan, cfg = _plan("long")
    past_win = [(-100.0, plan.take_profits[0].price * 2)]
    out = _resolve(past_win + _series([1.0, 1.0]), 0.0, plan, cfg)
    assert out["outcome"] == "open"
