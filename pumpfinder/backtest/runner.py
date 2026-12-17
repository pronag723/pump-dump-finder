"""Replay data/snapshots.jsonl through detector -> scoring -> risk and simulate
the outcome of each suggested trade against that token's later price points.

Security signals aren't stored in snapshots, so the on-chain filters are skipped
here (treated as unknown). Use backtests to tune the pump/score thresholds.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from rich.console import Console
from rich.table import Table

from ..detector import detect_pump
from ..models import Pair, SecurityInfo
from ..risk import build_plan
from ..scoring import score_candidate
from ..storage.state import SnapshotRecorder

console = Console()
ENTRY_TTL_H = 6.0

# Committed recording that reproduces the published result out of the box.
SAMPLE = Path(__file__).resolve().parents[2] / "data" / "snapshots.sample.jsonl.gz"


def _default_source() -> Path:
    """Your own recording if you have one, otherwise the bundled sample."""
    own = SnapshotRecorder(False).path
    return own if own.exists() else SAMPLE


def run_backtest(cfg, path: str | None = None) -> None:
    """Replay a recording and print the result table."""
    src = Path(path) if path else _default_source()
    if not src.exists():
        console.print(f"[red]No snapshot file at {src}.[/] Run the live tool with "
                      "modes.record_snapshots: true first.")
        return

    rows = SnapshotRecorder.load(src)
    console.print(f"Loaded [cyan]{len(rows)}[/] snapshots from {src.name}")
    _report(simulate(rows, cfg))


def summarise(trades: list[dict]) -> dict:
    """Headline metrics for a set of simulated trades (also used by the tests)."""
    resolved = [t for t in trades if t["outcome"] in ("win", "loss")]
    wins = [t for t in resolved if t["outcome"] == "win"]
    return {
        "signals": len(trades),
        "resolved": len(resolved),
        "wins": len(wins),
        "win_rate": (len(wins) / len(resolved) * 100) if resolved else 0.0,
        "total_r": sum(t["r"] for t in trades),
        "pnl": sum(t["pnl"] for t in trades),
        "open": sum(1 for t in trades if t["outcome"] == "open"),
        "cancelled": sum(1 for t in trades if t["outcome"] == "cancelled"),
    }


def simulate(rows: list[Pair], cfg) -> list[dict]:
    """Run the full pipeline over a snapshot recording and resolve every signal."""
    rows = sorted(rows, key=lambda p: p.fetched_at)

    # per-token price timeline for outcome resolution
    timeline: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for p in rows:
        if p.price_usd > 0:
            timeline[p.key].append((p.fetched_at, p.price_usd))

    min_alert = cfg.get("score.min_alert", 65)
    cooldown_s = cfg.get("cooldown", 1800)
    last_alert: dict[str, float] = {}

    trades = []
    for p in rows:
        sig = detect_pump(p, cfg)
        if not sig.is_pump:
            continue
        if p.fetched_at - last_alert.get(p.key, -1e18) < cooldown_s:
            continue
        score, _ = score_candidate(p, sig, SecurityInfo(source=""), cfg)
        if score < min_alert:
            continue
        last_alert[p.key] = p.fetched_at
        plan = build_plan(p, cfg)
        outcome = _resolve(timeline[p.key], p.fetched_at, plan, cfg)
        if outcome:
            trades.append(outcome)

    return trades


def _tp_fracs(cfg, n: int) -> list[float]:
    if n <= 0:
        return []
    sizes = [float(x) for x in (cfg.get("risk.tp_sizes", []) or [])[:n]]
    sizes += [1.0] * (n - len(sizes))
    total = sum(sizes)
    return [s / total for s in sizes] if total > 0 else [1.0 / n] * n


def _resolve(series: list[tuple[float, float]], t0: float, plan, cfg) -> dict | None:
    """Walk forward from t0: fill the entry (side-aware), bank each TP rung, then
    stop the remainder. Mirrors the live paper-trading logic for both sides.

    Entry types:
      limit  — wait for price to reach plan.entry (a bounce for shorts, a dip for
               longs). Right for fading/reverting setups.
      market — fill at the NEXT tick's actual price and rescale stop/TPs to keep
               the same % distances. Right for momentum/continuation setups, where a
               limit-at-signal only fills on an adverse retrace (kills the edge)."""
    short = plan.side == "short"
    market = (cfg.get("risk.entry_type", "limit") or "limit").lower() == "market"
    be_after_tp1 = bool(cfg.get("risk.move_stop_to_be_after_tp1", False))
    future = [(t, pr) for t, pr in series if t > t0]
    fracs = _tp_fracs(cfg, len(plan.take_profits))
    tps = [{"price": o.price, "frac": f, "hit": False} for o, f in zip(plan.take_profits, fracs)]

    filled = False
    entry = plan.entry
    stop = plan.stop
    remaining = plan.position_size
    banked = 0.0
    per_unit_risk = abs(plan.stop - plan.entry) or 1.0

    for t, pr in future:
        if not filled:
            if market:
                # fill now at the real tick price; rescale levels to preserve % gaps
                scale = pr / plan.entry if plan.entry else 1.0
                entry = pr
                stop = plan.stop * scale
                for tp in tps:
                    tp["price"] *= scale
                per_unit_risk = abs(stop - entry) or 1.0
                filled = True
                continue
            hit_entry = pr >= entry if short else pr <= entry
            if hit_entry:
                filled = True
            elif (t - t0) > ENTRY_TTL_H * 3600:
                return {"outcome": "cancelled", "pnl": 0.0, "r": 0.0}
            continue

        for tp in tps:
            if tp["hit"]:
                continue
            reached = pr <= tp["price"] if short else pr >= tp["price"]
            if not reached:
                continue
            qty = plan.position_size * tp["frac"]
            banked += (entry - tp["price"]) * qty if short else (tp["price"] - entry) * qty
            remaining -= qty
            tp["hit"] = True
            if be_after_tp1:
                stop = entry

        if remaining <= plan.position_size * 1e-9:
            return {"outcome": "win", "pnl": banked, "r": banked / (per_unit_risk * plan.position_size)}

        stopped = pr >= stop if short else pr <= stop
        if stopped:
            banked += (entry - stop) * remaining if short else (stop - entry) * remaining
            r = banked / (per_unit_risk * plan.position_size)
            return {"outcome": "win" if banked > 0 else "loss", "pnl": banked, "r": r}
    return {"outcome": "open", "pnl": banked, "r": 0.0} if filled else None


def _report(trades: list[dict]) -> None:
    if not trades:
        console.print("[yellow]No simulated trades triggered.[/] Try loosening thresholds "
                      "or recording more snapshots.")
        return
    s = summarise(trades)

    table = Table(title="Backtest results", show_header=True, header_style="bold")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    table.add_row("Signals taken", str(s["signals"]))
    table.add_row("Resolved (win/loss)", str(s["resolved"]))
    table.add_row("Wins", str(s["wins"]))
    table.add_row("Win rate", f"{s['win_rate']:.1f}%")
    table.add_row("Total R", f"{s['total_r']:+.1f}R")
    table.add_row("Total PnL", f"${s['pnl']:+,.2f}")
    table.add_row("Open/unresolved", str(s["open"]))
    table.add_row("Cancelled (no fill)", str(s["cancelled"]))
    console.print(table)
