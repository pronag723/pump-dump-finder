"""Position sizing — the part where a bug costs real money.

The contract is simple and absolute: if the stop is hit, the loss equals
`deposit * max_risk_pct / 100`. Every test here exists to defend that number.
"""

from __future__ import annotations

import pytest

from pumpfinder.risk import build_plan

from .conftest import make_cfg, make_pair


def _loss_at_stop(plan) -> float:
    """What the position actually loses if price reaches the stop."""
    return abs(plan.stop - plan.entry) * plan.position_size


# --- the risk budget ---------------------------------------------------------
@pytest.mark.parametrize("side", ["long", "short"])
@pytest.mark.parametrize("stop_pct", [2.0, 10.0, 35.0])
def test_worst_case_loss_always_equals_the_risk_budget(side, stop_pct):
    cfg = make_cfg(deposit=1000.0, max_risk_pct=2.0,
                   risk={"side": side, "stop_pct": stop_pct,
                         "max_liquidity_fraction": 1e9})  # cap disabled
    plan = build_plan(make_pair(price=1.0), cfg)
    assert _loss_at_stop(plan) == pytest.approx(20.0, rel=1e-9)
    assert plan.risk_pct == pytest.approx(2.0, rel=1e-9)


def test_a_wider_stop_buys_a_smaller_position_not_more_risk():
    tight = build_plan(make_pair(), make_cfg(
        risk={"stop_pct": 5.0, "max_liquidity_fraction": 1e9}))
    wide = build_plan(make_pair(), make_cfg(
        risk={"stop_pct": 20.0, "max_liquidity_fraction": 1e9}))
    assert wide.position_size < tight.position_size
    assert _loss_at_stop(wide) == pytest.approx(_loss_at_stop(tight))


def test_risk_scales_with_the_deposit():
    small = build_plan(make_pair(), make_cfg(
        deposit=100.0, risk={"max_liquidity_fraction": 1e9}))
    big = build_plan(make_pair(), make_cfg(
        deposit=10_000.0, risk={"max_liquidity_fraction": 1e9}))
    assert _loss_at_stop(big) == pytest.approx(100 * _loss_at_stop(small))


# --- direction ---------------------------------------------------------------
def test_long_geometry_stop_below_targets_above():
    plan = build_plan(make_pair(price=1.0), make_cfg(risk={"side": "long"}))
    assert plan.stop < plan.entry
    assert all(tp.price > plan.entry for tp in plan.take_profits)


def test_short_geometry_stop_above_targets_below():
    plan = build_plan(make_pair(price=1.0), make_cfg(risk={"side": "short"}))
    assert plan.stop > plan.entry
    assert all(tp.price < plan.entry for tp in plan.take_profits)


def test_closing_order_side_is_the_opposite_of_the_position():
    long_plan = build_plan(make_pair(), make_cfg(risk={"side": "long"}))
    short_plan = build_plan(make_pair(), make_cfg(risk={"side": "short"}))
    assert {o.side for o in long_plan.take_profits} == {"sell"}
    assert {o.side for o in short_plan.take_profits} == {"buy"}


def test_take_profits_sit_at_the_configured_r_multiples():
    cfg = make_cfg(risk={"side": "long", "take_profit_r": [1.0, 2.0, 3.0],
                         "max_liquidity_fraction": 1e9})
    plan = build_plan(make_pair(price=1.0), cfg)
    unit = plan.entry - plan.stop
    for tp, r in zip(plan.take_profits, [1.0, 2.0, 3.0]):
        assert tp.price == pytest.approx(plan.entry + r * unit)
        assert tp.r_multiple == r


def test_entry_pullback_moves_the_entry_against_the_trade():
    long_plan = build_plan(make_pair(price=1.0),
                           make_cfg(risk={"side": "long", "entry_pullback_pct": 5.0}))
    short_plan = build_plan(make_pair(price=1.0),
                            make_cfg(risk={"side": "short", "entry_pullback_pct": 5.0}))
    assert long_plan.entry == pytest.approx(0.95)    # buy the dip
    assert short_plan.entry == pytest.approx(1.05)   # sell the bounce


# --- liquidity cap -----------------------------------------------------------
def test_position_is_capped_to_a_fraction_of_pool_liquidity():
    cfg = make_cfg(deposit=1_000_000.0, max_risk_pct=2.0,
                   risk={"max_liquidity_fraction": 0.01})
    plan = build_plan(make_pair(liquidity=100_000.0), cfg)
    assert plan.capped_by_liquidity
    assert plan.notional == pytest.approx(1_000.0)   # 1% of the pool


def test_capping_reduces_the_risk_it_never_raises_it():
    cfg = make_cfg(deposit=1_000_000.0, max_risk_pct=2.0,
                   risk={"max_liquidity_fraction": 0.01})
    plan = build_plan(make_pair(liquidity=100_000.0), cfg)
    assert plan.risk_amount < 1_000_000.0 * 0.02
    assert _loss_at_stop(plan) == pytest.approx(plan.risk_amount)


def test_a_small_account_is_not_capped():
    cfg = make_cfg(deposit=300.0, max_risk_pct=2.0,
                   risk={"max_liquidity_fraction": 0.01})
    plan = build_plan(make_pair(liquidity=1_000_000.0), cfg)
    assert not plan.capped_by_liquidity


# --- grid --------------------------------------------------------------------
def test_grid_stacks_rungs_away_from_price_and_stops_beyond_all_of_them():
    cfg = make_cfg(risk={"side": "short", "entry_pullback_pct": 0.0,
                         "grid": {"levels": 3, "spacing_pct": 5.0},
                         "max_liquidity_fraction": 1e9})
    plan = build_plan(make_pair(price=1.0), cfg)
    assert len(plan.grid_entries) == 3
    assert plan.grid_entries == sorted(plan.grid_entries)      # stacked upward
    assert plan.entry == pytest.approx(sum(plan.grid_entries) / 3)  # average fill
    assert plan.stop > plan.grid_entries[-1]                   # above the whole grid


def test_the_whole_grid_still_risks_only_the_budget():
    """The point of the budgeted grid: a wider stop buys a smaller size."""
    cfg = make_cfg(deposit=1000.0, max_risk_pct=2.0,
                   risk={"side": "short", "grid": {"levels": 4, "spacing_pct": 5.0},
                         "max_liquidity_fraction": 1e9})
    plan = build_plan(make_pair(price=1.0), cfg)
    assert _loss_at_stop(plan) == pytest.approx(20.0, rel=1e-9)


def test_single_level_grid_is_a_plain_entry():
    cfg = make_cfg(risk={"grid": {"levels": 1, "spacing_pct": 5.0},
                         "max_liquidity_fraction": 1e9})
    plan = build_plan(make_pair(price=1.0), cfg)
    assert plan.grid_entries == [pytest.approx(plan.entry)]


def test_zero_price_does_not_explode():
    plan = build_plan(make_pair(price=0.0), make_cfg())
    assert plan.position_size == 0.0
