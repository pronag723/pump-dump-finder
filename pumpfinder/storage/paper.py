"""Paper-trading ledger — tracks hypothetical fills & PnL of suggested orders.

State machine per position: pending -> open -> closed.
  pending: waiting for price to reach the limit entry (cancels after entry_ttl_h).
  open:    filled; banks each take-profit rung as price reaches it, and closes the
           remainder at the stop (or the last rung). Optionally trails the stop to
           breakeven once the first rung is banked.
Still a simplification (snapshot prices, no intrabar fills) but partial scale-outs
make the PnL far more honest than the old all-or-nothing-at-the-last-TP model.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from ..config import ROOT
from ..models import Candidate, Pair

DATA = ROOT / "data"
ENTRY_TTL_H = 6.0


class PaperBook:
    def __init__(self, enabled: bool, cfg=None):
        self.enabled = enabled
        self.path = DATA / "paper.json"
        self.positions: list[dict] = []
        # Scale-out sizing across the TP ladder (auto-normalised). Defaults to an
        # equal split across however many rungs the plan has.
        self.tp_sizes = (cfg.get("risk.tp_sizes", []) if cfg else []) or []
        self.be_after_tp1 = bool(cfg.get("risk.move_stop_to_be_after_tp1", False)) if cfg else False
        # Entry type: "market" fills at the next observed price (momentum/continuation);
        # "limit" waits for price to reach the entry (fade/revert). See runner._resolve.
        self.market_entry = (cfg.get("risk.entry_type", "limit") if cfg else "limit") == "market"
        if enabled:
            DATA.mkdir(exist_ok=True)
            self._load()

    def _tp_fracs(self, n: int) -> list[float]:
        if n <= 0:
            return []
        sizes = [float(x) for x in self.tp_sizes[:n]] if self.tp_sizes else []
        if len(sizes) < n:                      # pad/equal-split the rest
            sizes += [1.0] * (n - len(sizes))
        total = sum(sizes)
        return [s / total for s in sizes] if total > 0 else [1.0 / n] * n

    def _load(self) -> None:
        if self.path.exists():
            try:
                self.positions = json.loads(self.path.read_text("utf-8"))
            except (ValueError, OSError):
                self.positions = []

    def _save(self) -> None:
        if self.enabled:
            self.path.write_text(json.dumps(self.positions, indent=2), "utf-8")

    def _active_for(self, key: str) -> dict | None:
        for p in self.positions:
            if p["key"] == key and p["status"] in ("pending", "open"):
                return p
        return None

    def open_from(self, c: Candidate) -> None:
        if not self.enabled or self._active_for(c.pair.key):
            return
        tp_prices = [o.price for o in c.plan.take_profits] or [c.plan.entry]
        fracs = self._tp_fracs(len(tp_prices))
        self.positions.append({
            "key": c.pair.key,
            "symbol": c.pair.symbol,
            "side": c.plan.side,
            "status": "pending",
            "entry": c.plan.entry,
            "stop": c.plan.stop,
            "tps": [{"price": p, "frac": f, "hit": False} for p, f in zip(tp_prices, fracs)],
            "tp_final": tp_prices[-1],
            "size": c.plan.position_size,
            "remaining": c.plan.position_size,
            "banked_pnl": 0.0,
            "risk": c.plan.risk_amount,
            "opened_at": time.time(),
            "filled_at": None,
            "closed_at": None,
            "exit": None,
            "pnl": None,
            "outcome": None,
        })
        self._save()

    def update(self, pairs: list[Pair]) -> None:
        if not self.enabled:
            return
        prices = {p.key: p.price_usd for p in pairs if p.price_usd > 0}
        changed = False
        for pos in self.positions:
            price = prices.get(pos["key"])
            if price is None or pos["status"] not in ("pending", "open"):
                continue
            side = pos.get("side", "long")

            # ── pending: wait for fill or expire ──────────────
            if pos["status"] == "pending":
                # Market: fill at this price now, rescaling stop/TPs to keep % gaps.
                # Limit: long fills on a dip to entry, short on a bounce to entry.
                if self.market_entry:
                    filled = True
                    scale = price / pos["entry"] if pos["entry"] else 1.0
                    pos["entry"] = price
                    pos["stop"] *= scale
                    for tp in pos.get("tps", []):
                        tp["price"] *= scale
                    pos["tp_final"] = pos.get("tp_final", price) * scale
                else:
                    filled = price <= pos["entry"] if side == "long" else price >= pos["entry"]
                if filled:
                    pos["status"] = "open"
                    pos["filled_at"] = time.time()
                    changed = True
                elif (time.time() - pos["opened_at"]) > ENTRY_TTL_H * 3600:
                    pos["status"] = "closed"
                    pos["outcome"] = "cancelled"
                    pos["closed_at"] = time.time()
                    changed = True

            # ── open: bank TP rungs, then stop the remainder ──
            elif pos["status"] == "open":
                if self._advance_open(pos, price):
                    changed = True
        if changed:
            self._save()

    def _advance_open(self, pos: dict, price: float) -> bool:
        """Bank any TP rungs reached, trail stop to breakeven, then check the stop.
        A single price can't be both past a TP and past the stop (opposite sides of
        entry), so at most one direction triggers per snapshot."""
        side = pos.get("side", "long")
        entry = pos["entry"]
        changed = False

        for tp in pos.get("tps", []):
            if tp["hit"]:
                continue
            reached = price <= tp["price"] if side == "short" else price >= tp["price"]
            if not reached:
                continue
            qty = pos["size"] * tp["frac"]
            pos["banked_pnl"] += (entry - tp["price"]) * qty if side == "short" \
                else (tp["price"] - entry) * qty
            pos["remaining"] = max(0.0, pos["remaining"] - qty)
            tp["hit"] = True
            changed = True
            if self.be_after_tp1:                       # first rung banked => risk-free
                pos["stop"] = entry

        if pos["remaining"] <= pos["size"] * 1e-9:      # whole position scaled out
            _finalize(pos, "win")
            return True

        stopped = price >= pos["stop"] if side == "short" else price <= pos["stop"]
        if stopped:
            pos["banked_pnl"] += (entry - pos["stop"]) * pos["remaining"] if side == "short" \
                else (pos["stop"] - entry) * pos["remaining"]
            pos["remaining"] = 0.0
            _finalize(pos, "win" if pos["banked_pnl"] > 0 else "stop", exit_price=pos["stop"])
            return True
        return changed

    def summary(self) -> dict:
        closed = [p for p in self.positions if p["status"] == "closed" and p.get("pnl") is not None]
        wins = [p for p in closed if p["pnl"] > 0]
        pnl = sum(p["pnl"] for p in closed)
        return {
            "open": sum(1 for p in self.positions if p["status"] == "open"),
            "pending": sum(1 for p in self.positions if p["status"] == "pending"),
            "closed": len(closed),
            "wins": len(wins),
            "win_rate": (len(wins) / len(closed) * 100) if closed else 0.0,
            "pnl": pnl,
        }


def _finalize(pos: dict, outcome: str, exit_price: float | None = None) -> None:
    """Close a (possibly partially scaled-out) position using its banked PnL."""
    pos["status"] = "closed"
    pos["exit"] = exit_price if exit_price is not None else pos.get("tp_final")
    pos["closed_at"] = time.time()
    pos["pnl"] = pos.get("banked_pnl", 0.0)
    pos["outcome"] = outcome
