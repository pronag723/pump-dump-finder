"""Turn a candidate into risk-sized limit orders, long OR short.

The stop-loss caps the loss; position size is derived so the worst case equals
the configured % of the deposit:

    risk_amount      = deposit * max_risk_pct / 100
    per_unit_risk    = |stop - entry|
    position_size    = risk_amount / per_unit_risk

For SHORTS (which is what the pump/dump thesis actually suggests), we sell at a
small bounce above the current price, stop is ABOVE entry, and take-profits sit
BELOW entry — the inverse of a long.

Position notional is also capped to a fraction of pool liquidity so the
suggested size stays executable without absurd slippage.
"""

from __future__ import annotations

from ..models import Order, Pair, TradePlan


def build_plan(pair: Pair, cfg) -> TradePlan:
    deposit = float(cfg.get("deposit", 1000.0))
    max_risk_pct = float(cfg.get("max_risk_pct", 1.0))
    side = (cfg.get("risk.side", "long") or "long").lower()
    pullback = float(cfg.get("risk.entry_pullback_pct", 4.0)) / 100
    stop_pct = float(cfg.get("risk.stop_pct", 10.0)) / 100
    tp_rs = cfg.get("risk.take_profit_r", [1.0, 2.0, 4.0]) or []
    max_liq_frac = float(cfg.get("risk.max_liquidity_fraction", 0.01))

    # Optional budgeted grid: scale into the position across several rungs and use
    # ONE far stop above (short) / below (long) the whole grid. The position is sized
    # off the AVERAGE entry so the grid's *aggregate* worst case still equals
    # max_risk_pct — a wider stop with smaller size, never an uncapped "move it further".
    grid_levels = int(cfg.get("risk.grid.levels", 1) or 1)
    grid_spacing = float(cfg.get("risk.grid.spacing_pct", 0.0)) / 100

    price = pair.price_usd
    grid_entries: list[float] = []

    if side == "short":
        # First rung on a bounce up; extra rungs stacked further up. Stop ABOVE the top rung.
        first = price * (1 + pullback)
        grid_entries = [first * (1 + i * grid_spacing) for i in range(max(1, grid_levels))]
        entry = sum(grid_entries) / len(grid_entries)        # average fill
        stop = grid_entries[-1] * (1 + stop_pct)             # above the whole grid
        per_unit_risk = stop - entry
        tp_prices = [entry - r * per_unit_risk for r in tp_rs]
        order_side = "buy"   # closing a short = buy back
    else:
        first = price * (1 - pullback)
        grid_entries = [first * (1 - i * grid_spacing) for i in range(max(1, grid_levels))]
        entry = sum(grid_entries) / len(grid_entries)
        stop = grid_entries[-1] * (1 - stop_pct)
        per_unit_risk = entry - stop
        tp_prices = [entry + r * per_unit_risk for r in tp_rs]
        order_side = "sell"   # closing a long = sell

    risk_amount = deposit * max_risk_pct / 100
    position_size = risk_amount / per_unit_risk if per_unit_risk > 0 else 0.0
    notional = position_size * entry

    # liquidity-aware cap
    capped = False
    max_notional = pair.liquidity_usd * max_liq_frac
    if max_notional > 0 and notional > max_notional:
        capped = True
        notional = max_notional
        position_size = notional / entry if entry > 0 else 0.0
        risk_amount = position_size * per_unit_risk

    take_profits = [
        Order(side=order_side, label=f"tp{i+1}", price=tp_prices[i], r_multiple=r)
        for i, r in enumerate(tp_rs)
    ]

    return TradePlan(
        entry=entry,
        stop=stop,
        take_profits=take_profits,
        position_size=position_size,
        notional=notional,
        risk_amount=risk_amount,
        risk_pct=(risk_amount / deposit * 100) if deposit else 0.0,
        capped_by_liquidity=capped,
        side=side,
        grid_entries=grid_entries,
    )
