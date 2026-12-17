"""Every gate in the pump detector, one test per way a candidate can be rejected."""

from __future__ import annotations

import pytest

from pumpfinder.detector import detect_pump
from pumpfinder.detector.pump import _vol_spike

from .conftest import make_cfg, make_pair


def test_baseline_candidate_is_a_pump(cfg):
    assert detect_pump(make_pair(), cfg).is_pump


def test_reasons_describe_the_signal_when_it_fires(cfg):
    sig = detect_pump(make_pair(), cfg)
    joined = " ".join(sig.reasons)
    assert "+40.0%" in joined and "10.0x volume" in joined and "80% buys" in joined


# --- rejection gates ---------------------------------------------------------
def test_thin_liquidity_is_rejected(cfg):
    sig = detect_pump(make_pair(liquidity=1_000), cfg)
    assert not sig.is_pump
    assert any("liquidity" in r for r in sig.reasons)


def test_small_move_is_rejected(cfg):
    sig = detect_pump(make_pair(h1_pct=5.0), cfg)
    assert not sig.is_pump
    assert any("price" in r for r in sig.reasons)


def test_weak_volume_spike_is_rejected(cfg):
    # h1 volume equal to the hourly baseline == 1x, far below the 6x floor.
    sig = detect_pump(make_pair(h1_vol=10_000, h24_vol=240_000), cfg)
    assert not sig.is_pump
    assert any("vol spike" in r for r in sig.reasons)


def test_selling_pressure_is_rejected(cfg):
    sig = detect_pump(make_pair(buys=20, sells=80), cfg)
    assert not sig.is_pump
    assert any("buy pressure" in r for r in sig.reasons)


def test_old_pair_is_rejected_when_a_max_age_is_set():
    cfg = make_cfg(pump={"max_pair_age_hours": 24})
    assert not detect_pump(make_pair(age_hours=100), cfg).is_pump
    assert detect_pump(make_pair(age_hours=5), cfg).is_pump


def test_age_zero_means_no_maximum(cfg):
    """max_pair_age_hours: 0 disables the gate rather than rejecting everything."""
    assert detect_pump(make_pair(age_hours=10_000), cfg).is_pump


def test_unknown_age_never_blocks():
    cfg = make_cfg(pump={"max_pair_age_hours": 24})
    sig = detect_pump(make_pair(age_hours=None), cfg)
    assert sig.pair_age_hours is None
    assert sig.is_pump


# --- directional gates -------------------------------------------------------
def test_long_continuation_requires_the_move_to_still_be_rising():
    cfg = make_cfg(risk={"side": "long"},
                   pump={"require_continuation": True, "continuation_m5_pct": 1.0})
    assert detect_pump(make_pair(m5_pct=+3.0), cfg).is_pump
    rejected = detect_pump(make_pair(m5_pct=-3.0), cfg)
    assert not rejected.is_pump
    assert any("continuation" in r for r in rejected.reasons)


def test_short_rollover_requires_the_move_to_have_turned_down():
    cfg = make_cfg(risk={"side": "short"},
                   pump={"require_rollover": True, "rollover_m5_pct": 2.0})
    assert detect_pump(make_pair(m5_pct=-5.0), cfg).is_pump
    rejected = detect_pump(make_pair(m5_pct=+3.0), cfg)
    assert not rejected.is_pump
    assert any("rollover" in r for r in rejected.reasons)


def test_the_two_directional_gates_are_mutually_exclusive():
    """A long config must not be silently filtered by the short gate."""
    cfg = make_cfg(risk={"side": "long"}, pump={"require_rollover": True})
    assert detect_pump(make_pair(m5_pct=+3.0), cfg).is_pump


# --- A+ mode -----------------------------------------------------------------
def test_aplus_mode_tightens_every_threshold():
    cfg = make_cfg(
        risk={"side": "short"},
        setups={"aplus_only": True,
                "aplus": {"min_price_pct": 40.0, "min_vol_spike": 8.0,
                          "min_liquidity_usd": 50_000, "rollover_m5_pct": 4.0,
                          "max_buy_pressure": 0.80}},
    )
    # Clears the ordinary config, not the A+ one (30% < 40%).
    assert not detect_pump(make_pair(h1_pct=30.0, m5_pct=-6.0), cfg).is_pump
    assert detect_pump(make_pair(h1_pct=50.0, m5_pct=-6.0, buys=70, sells=30), cfg).is_pump


def test_aplus_rejects_when_buyers_are_still_in_control():
    """The buy-pressure ceiling: no point shorting a pump nobody is selling."""
    cfg = make_cfg(
        risk={"side": "short"},
        setups={"aplus_only": True, "aplus": {"max_buy_pressure": 0.80}},
    )
    sig = detect_pump(make_pair(h1_pct=50.0, m5_pct=-6.0, buys=95, sells=5), cfg)
    assert not sig.is_pump
    assert any("buyers still in control" in r for r in sig.reasons)


# --- volume spike maths ------------------------------------------------------
def test_vol_spike_is_measured_against_the_pairs_own_baseline():
    pair = make_pair(h1_vol=50_000, h24_vol=240_000)  # baseline 10k/h -> 5x
    assert _vol_spike(pair, "h1") == pytest.approx(5.0)


def test_vol_spike_normalises_shorter_windows_to_an_hourly_rate():
    pair = make_pair(h1_vol=12_000, h24_vol=240_000)  # m5 volume = 1_000 over 5min
    assert _vol_spike(pair, "m5") == pytest.approx(1.2, rel=1e-3)


def test_vol_spike_is_zero_without_a_baseline():
    """No 24h history means no spike, not a division by zero."""
    assert _vol_spike(make_pair(h24_vol=0.0), "h1") == 0.0


def test_buy_pressure_is_none_without_transactions():
    pair = make_pair(buys=0, sells=0)
    assert pair.buy_pressure("h1") is None
    assert detect_pump(pair, make_cfg()).is_pump  # unknown must not block
