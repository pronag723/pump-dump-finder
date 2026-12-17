"""Combine pump + on-chain signals into a 0–100 setup score.

Higher score = stronger "pump that tends to precede a dump" profile. Note that
some inputs (holder concentration, fresh-money inflow) are *risk* signals: they
raise the score because they make a sharp reversal more likely — which is exactly
the setup this tool hunts. The risk module then sizes the trade so a reversal only
costs you the configured % of deposit.
"""

from __future__ import annotations

from ..models import Pair, PumpSignal, SecurityInfo


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def passes_filters(sec: SecurityInfo, cfg) -> tuple[bool, str]:
    """Hard safety gate. Returns (ok, reason_if_blocked)."""
    f = cfg.get("onchain.filters", {}) or {}
    if f.get("drop_honeypot", True) and sec.is_honeypot is True:
        return False, "honeypot (cannot sell)"
    if f.get("drop_unlocked_lp", False) and sec.lp_locked is False:
        return False, "LP not locked"
    if f.get("drop_mintable", False) and sec.mintable is True:
        return False, "mint authority active"
    mt = f.get("max_top10_holders_pct")
    if mt is not None and sec.top10_holders_pct is not None and sec.top10_holders_pct > mt:
        return False, f"top-10 hold {sec.top10_holders_pct:.0f}% > {mt}%"
    bt = f.get("max_buy_tax_pct")
    if bt is not None and sec.buy_tax_pct is not None and sec.buy_tax_pct > bt:
        return False, f"buy tax {sec.buy_tax_pct:.0f}% > {bt}%"
    st = f.get("max_sell_tax_pct")
    if st is not None and sec.sell_tax_pct is not None and sec.sell_tax_pct > st:
        return False, f"sell tax {sec.sell_tax_pct:.0f}% > {st}%"
    return True, ""


def score_candidate(pair: Pair, pump: PumpSignal, sec: SecurityInfo, cfg) -> tuple[float, dict]:
    weights = cfg.get("score.weights", {}) or {}
    min_price = cfg.get("pump.min_price_pct", 15.0)
    min_spike = cfg.get("pump.min_vol_spike", 3.0)

    # --- normalise each signal to 0..1 ---
    price_momentum = _clamp((pump.price_pct - min_price) / max(1.0, 100 - min_price))
    volume_spike = _clamp((pump.vol_spike - min_spike) / max(1.0, 10 - min_spike))
    buy_pressure = _clamp(((pump.buy_pressure or 0.5) - 0.5) / 0.5)

    if pump.pair_age_hours is None:
        freshness = 0.3
    else:
        freshness = _clamp(1 - pump.pair_age_hours / 72.0)

    # risk signals: unknown => neutral 0.5 so we neither reward nor punish blindly
    holder_conc = (sec.top10_holders_pct / 100.0) if sec.top10_holders_pct is not None else 0.5
    holder_conc = _clamp(holder_conc)
    fresh_money = _clamp(freshness * 0.5 + buy_pressure * 0.5)

    components = {
        "price_momentum": price_momentum,
        "volume_spike": volume_spike,
        "buy_pressure": buy_pressure,
        "freshness": freshness,
        "holder_concentration": holder_conc,
        "fresh_money_inflow": fresh_money,
    }

    total_w = sum(weights.get(k, 1.0) for k in components) or 1.0
    score = sum(components[k] * weights.get(k, 1.0) for k in components) / total_w * 100

    breakdown = {k: round(v * 100) for k, v in components.items()}
    return round(score, 1), breakdown
