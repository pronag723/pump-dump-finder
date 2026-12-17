"""Shared fixtures: a config builder and a synthetic Pair factory."""

from __future__ import annotations

import time

import pytest

from pumpfinder.config import Config
from pumpfinder.models import Pair

# A baseline config that passes every gate, so each test can flip exactly one
# thing and see the gate it cares about fire.
BASE = {
    "deposit": 1000.0,
    "max_risk_pct": 2.0,
    "cooldown": 0,
    "pump": {
        "window": "h1",
        "min_price_pct": 20.0,
        "min_vol_spike": 6.0,
        "min_buy_pressure": 0.55,
        "max_pair_age_hours": 0,
        "min_liquidity_usd": 20_000,
        "require_rollover": False,
        "rollover_m5_pct": 2.0,
        "require_continuation": False,
        "continuation_m5_pct": 1.0,
    },
    "setups": {"aplus_only": False},
    "score": {"min_alert": 50, "weights": {}},
    "risk": {
        "side": "long",
        "entry_type": "market",
        "entry_pullback_pct": 0.0,
        "stop_pct": 10.0,
        "take_profit_r": [1.5, 2.5],
        "tp_sizes": [0.5, 0.5],
        "move_stop_to_be_after_tp1": False,
        "grid": {"levels": 1, "spacing_pct": 5.0},
        "max_liquidity_fraction": 0.01,
    },
    "onchain": {"filters": {}},
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def make_cfg(**over) -> Config:
    """Config(BASE) with nested overrides, e.g. make_cfg(pump={'min_price_pct': 5})."""
    return Config(_deep_merge(BASE, over))


@pytest.fixture
def cfg() -> Config:
    return make_cfg()


def make_pair(
    *,
    price: float = 1.0,
    h1_pct: float = 40.0,
    m5_pct: float = 2.0,
    h1_vol: float = 100_000.0,
    h24_vol: float = 240_000.0,   # hourly baseline 10_000 -> 10x spike
    buys: int = 80,
    sells: int = 20,
    liquidity: float = 100_000.0,
    age_hours: float | None = 10.0,
    symbol: str = "TEST",
) -> Pair:
    created = 0 if age_hours is None else int((time.time() - age_hours * 3600) * 1000)
    return Pair(
        chain="solana",
        dex="raydium",
        pair_address="0xpair",
        token_address="0xtoken",
        symbol=symbol,
        name=symbol,
        price_usd=price,
        price_change={"m5": m5_pct, "h1": h1_pct, "h6": h1_pct, "h24": h1_pct},
        volume={"m5": h1_vol / 12, "h1": h1_vol, "h6": h1_vol, "h24": h24_vol},
        txns={w: {"buys": buys, "sells": sells} for w in ("m5", "h1", "h6", "h24")},
        liquidity_usd=liquidity,
        fdv=1_000_000.0,
        market_cap=1_000_000.0,
        pair_created_at_ms=created,
        source="test",
        fetched_at=time.time(),
    )
