"""Rule-based pump detection from a single Pair snapshot.

A "pump" is a sharp price move backed by a volume spike and net buying, over the
configured window. Volume spike is measured against the pair's own recent baseline
(the 24h hourly average), so it adapts per-coin instead of using an absolute number.
"""

from __future__ import annotations

import time

from ..models import Pair, PumpSignal

# DexScreener window -> hours it covers (for normalising volume to an hourly rate)
WINDOW_HOURS = {"m5": 5 / 60, "h1": 1.0, "h6": 6.0, "h24": 24.0}


def _vol_spike(pair: Pair, window: str) -> float:
    """Volume rate over `window` vs. the 24h hourly-average baseline."""
    win_vol = pair.volume.get(window, 0.0)
    win_hours = WINDOW_HOURS.get(window, 1.0)
    baseline_hourly = pair.volume.get("h24", 0.0) / 24.0
    if baseline_hourly <= 0:
        return 0.0
    win_hourly = win_vol / win_hours if win_hours else 0.0
    return win_hourly / baseline_hourly


def _age_hours(pair: Pair) -> float | None:
    if not pair.pair_created_at_ms:
        return None
    return max(0.0, (time.time() * 1000 - pair.pair_created_at_ms) / 3_600_000)


def detect_pump(pair: Pair, cfg) -> PumpSignal:
    window = cfg.get("pump.window", "h1")
    min_price = cfg.get("pump.min_price_pct", 15.0)
    min_spike = cfg.get("pump.min_vol_spike", 3.0)
    min_buy = cfg.get("pump.min_buy_pressure", 0.55)
    max_age = cfg.get("pump.max_pair_age_hours", 0)
    min_liq = cfg.get("pump.min_liquidity_usd", 20000)
    # Side drives which "freshness of the move" gate we apply (see below).
    side = (cfg.get("risk.side", "long") or "long").lower()
    # Rollover gate (SHORT): only flag once the pump has started to roll over —
    # the longer window is still up big, but the most recent (m5) window has turned
    # negative. Stops us shorting raw strength (the #1 cause of stops).
    require_rollover = bool(cfg.get("pump.require_rollover", False))
    rollover_m5_pct = float(cfg.get("pump.rollover_m5_pct", 2.0))
    # Continuation gate (LONG): the inverse — only go long while the move is STILL
    # rising on m5, i.e. buy confirmed strength, don't catch a falling knife. The
    # strategy bake-off on the 12.6h dataset showed long continuation is the single
    # best edge (expR +0.37) and every short variant lost.
    require_continuation = bool(cfg.get("pump.require_continuation", False))
    continuation_m5_pct = float(cfg.get("pump.continuation_m5_pct", 1.0))

    # A+ mode: take only the highest-conviction *exhaustion* setups. Tightens the
    # thresholds and adds a buy-pressure CEILING — if buyers are still firmly in
    # control there's no reason to short yet, no matter how big the pump.
    if bool(cfg.get("setups.aplus_only", False)):
        min_price = max(min_price, float(cfg.get("setups.aplus.min_price_pct", 40.0)))
        min_spike = max(min_spike, float(cfg.get("setups.aplus.min_vol_spike", 8.0)))
        min_liq = max(min_liq, float(cfg.get("setups.aplus.min_liquidity_usd", 50000)))
        require_rollover = True
        rollover_m5_pct = max(rollover_m5_pct, float(cfg.get("setups.aplus.rollover_m5_pct", 4.0)))
        max_buy_pressure = float(cfg.get("setups.aplus.max_buy_pressure", 0.80))
    else:
        max_buy_pressure = 1.0

    price_pct = pair.price_change.get(window, 0.0)
    spike = _vol_spike(pair, window)
    buy_p = pair.buy_pressure(window)
    age = _age_hours(pair)
    m5_pct = pair.price_change.get("m5", 0.0)

    reasons, ok = [], True

    if pair.liquidity_usd < min_liq:
        ok = False
        reasons.append(f"liquidity ${pair.liquidity_usd:,.0f} < ${min_liq:,.0f}")
    if price_pct < min_price:
        ok = False
        reasons.append(f"price +{price_pct:.1f}% < +{min_price:.1f}%")
    if spike < min_spike:
        ok = False
        reasons.append(f"vol spike {spike:.1f}x < {min_spike:.1f}x")
    if buy_p is not None and buy_p < min_buy:
        ok = False
        reasons.append(f"buy pressure {buy_p:.0%} < {min_buy:.0%}")
    if buy_p is not None and buy_p > max_buy_pressure:
        ok = False
        reasons.append(f"buy pressure {buy_p:.0%} > {max_buy_pressure:.0%} (buyers still in control)")
    if max_age and age is not None and age > max_age:
        ok = False
        reasons.append(f"pair age {age:.0f}h > {max_age}h")
    if side == "short" and require_rollover and m5_pct > -rollover_m5_pct:
        ok = False
        reasons.append(f"no rollover: m5 {m5_pct:+.1f}% > -{rollover_m5_pct:.1f}%")
    if side == "long" and require_continuation and m5_pct < continuation_m5_pct:
        ok = False
        reasons.append(f"no continuation: m5 {m5_pct:+.1f}% < +{continuation_m5_pct:.1f}%")

    if ok:
        reasons = [f"+{price_pct:.1f}% / {window}", f"{spike:.1f}x volume"]
        if side == "short" and require_rollover:
            reasons.append(f"rolling over {m5_pct:+.1f}% / m5")
        if side == "long" and require_continuation:
            reasons.append(f"still rising {m5_pct:+.1f}% / m5")
        if buy_p is not None:
            reasons.append(f"{buy_p:.0%} buys")

    return PumpSignal(
        is_pump=ok,
        price_pct=price_pct,
        vol_spike=spike,
        buy_pressure=buy_p,
        pair_age_hours=age,
        reasons=reasons,
    )
