"""Scoring and the hard on-chain safety gate."""

from __future__ import annotations

import pytest

from pumpfinder.detector import detect_pump
from pumpfinder.models import SecurityInfo
from pumpfinder.scoring import score_candidate
from pumpfinder.scoring.score import passes_filters

from .conftest import make_cfg, make_pair

UNKNOWN = SecurityInfo(source="")


def _score(pair, cfg=None, sec=UNKNOWN):
    cfg = cfg or make_cfg()
    return score_candidate(pair, detect_pump(pair, cfg), sec, cfg)


# --- score shape -------------------------------------------------------------
def test_score_is_bounded_and_breakdown_is_complete():
    score, breakdown = _score(make_pair())
    assert 0 <= score <= 100
    assert set(breakdown) == {
        "price_momentum", "volume_spike", "buy_pressure",
        "freshness", "holder_concentration", "fresh_money_inflow",
    }
    assert all(0 <= v <= 100 for v in breakdown.values())


def test_extreme_inputs_stay_inside_the_range():
    score, breakdown = _score(make_pair(h1_pct=100_000.0, h1_vol=1e12, buys=1_000, sells=0))
    assert 0 <= score <= 100
    assert all(0 <= v <= 100 for v in breakdown.values())


def test_a_bigger_pump_scores_higher():
    weak, _ = _score(make_pair(h1_pct=22.0))
    strong, _ = _score(make_pair(h1_pct=90.0))
    assert strong > weak


def test_a_bigger_volume_spike_scores_higher():
    weak, _ = _score(make_pair(h1_vol=61_000))
    strong, _ = _score(make_pair(h1_vol=300_000))
    assert strong > weak


def test_a_fresher_pair_scores_higher():
    old, _ = _score(make_pair(age_hours=70))
    fresh, _ = _score(make_pair(age_hours=1))
    assert fresh > old


def test_unknown_security_data_is_scored_neutrally():
    """No on-chain data must neither reward nor punish a candidate."""
    _, breakdown = _score(make_pair())
    assert breakdown["holder_concentration"] == 50


def test_concentrated_holders_raise_the_dump_risk_score():
    spread, _ = _score(make_pair(), sec=SecurityInfo(top10_holders_pct=10.0, source="goplus"))
    whale, _ = _score(make_pair(), sec=SecurityInfo(top10_holders_pct=95.0, source="goplus"))
    assert whale > spread


def test_weights_change_the_answer():
    pair = make_pair(h1_pct=90.0)
    momentum_heavy = make_cfg(score={"weights": {"price_momentum": 10.0}})
    flat = make_cfg(score={"weights": {}})
    assert _score(pair, momentum_heavy)[0] != _score(pair, flat)[0]


# --- hard safety filters -----------------------------------------------------
def test_honeypot_is_always_dropped():
    cfg = make_cfg(onchain={"filters": {"drop_honeypot": True}})
    ok, reason = passes_filters(SecurityInfo(is_honeypot=True, source="goplus"), cfg)
    assert not ok and "honeypot" in reason


def test_unknown_security_passes_the_filters():
    """Missing data is not evidence of danger — the score handles the uncertainty."""
    ok, _ = passes_filters(UNKNOWN, make_cfg(onchain={"filters": {"drop_honeypot": True}}))
    assert ok


@pytest.mark.parametrize(
    "filters,sec,expect_blocked",
    [
        ({"drop_unlocked_lp": True}, SecurityInfo(lp_locked=False, source="g"), True),
        ({"drop_unlocked_lp": True}, SecurityInfo(lp_locked=True, source="g"), False),
        ({"drop_unlocked_lp": False}, SecurityInfo(lp_locked=False, source="g"), False),
        ({"drop_mintable": True}, SecurityInfo(mintable=True, source="g"), True),
        ({"max_top10_holders_pct": 90}, SecurityInfo(top10_holders_pct=95.0, source="g"), True),
        ({"max_top10_holders_pct": 90}, SecurityInfo(top10_holders_pct=50.0, source="g"), False),
        ({"max_buy_tax_pct": 15}, SecurityInfo(buy_tax_pct=30.0, source="g"), True),
        ({"max_sell_tax_pct": 15}, SecurityInfo(sell_tax_pct=99.0, source="g"), True),
    ],
)
def test_each_filter_blocks_exactly_what_it_claims(filters, sec, expect_blocked):
    ok, _ = passes_filters(sec, make_cfg(onchain={"filters": filters}))
    assert ok is not expect_blocked


def test_security_info_reports_when_it_knows_nothing():
    assert UNKNOWN.unknown
    assert not SecurityInfo(is_honeypot=False, source="goplus").unknown
