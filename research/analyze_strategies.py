"""Strategy bake-off on data/snapshots.jsonl.

Builds per-token timelines, then runs a battery of entry strategies (long/short,
momentum/mean-reversion/breakout) with a generic forward resolver. Reports
expectancy in R and net % AFTER round-trip cost — not win rate.

Each "trade": enter at the NEXT snapshot price after the signal (no same-bar
lookahead), walk the token's series forward, exit on TP%, stop%, or max-hold.
One open trade per token at a time (no overlap). R = pnl% / stop%.
"""
import collections
import gzip
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Your own full recording if you have one, else the committed sample.
PATH = sys.argv[1] if len(sys.argv) > 1 else (
    ROOT / "data" / "snapshots.jsonl"
    if (ROOT / "data" / "snapshots.jsonl").exists()
    else ROOT / "data" / "snapshots.sample.jsonl.gz"
)
COST_PCT = 0.6          # round-trip cost (fees+slippage), % of notional
MAX_HOLD_H = 6.0

def load():
    rows = []
    path = Path(PATH)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as f:
        for line in f:
            try: d = json.loads(line)
            except: continue
            if d.get("price_usd", 0) <= 0: continue
            rows.append(d)
    rows.sort(key=lambda d: d.get("fetched_at", 0))
    timeline = collections.defaultdict(list)   # key -> [(t, price)]
    for d in rows:
        k = f"{d.get('chain')}:{d.get('token_address')}"
        timeline[k].append((d["fetched_at"], d["price_usd"]))
    return rows, timeline

def vol_spike(d, window):
    v = d.get("volume", {}) or {}
    wh = {"m5": 5/60, "h1": 1.0, "h6": 6.0}.get(window, 1.0)
    base = (v.get("h24", 0.0) or 0.0) / 24.0
    if base <= 0: return 0.0
    return (v.get(window, 0.0) or 0.0) / wh / base

def buy_pressure(d, window):
    t = (d.get("txns", {}) or {}).get(window) or {}
    b, s = t.get("buys", 0), t.get("sells", 0)
    return b / (b + s) if (b + s) else None

def pc(d, w):
    return (d.get("price_change", {}) or {}).get(w, 0.0)

def liq(d):
    return d.get("liquidity_usd", 0.0) or 0.0

# ── strategies: each returns "long"/"short"/None for a snapshot ──
def s_short_pump_rollover(d):   # current strategy
    if liq(d) < 20000: return None
    if pc(d,"h1") >= 15 and pc(d,"m5") <= -2 and vol_spike(d,"h1") >= 5:
        return "short"
def s_long_momentum(d):
    if liq(d) < 20000: return None
    bp = buy_pressure(d,"h1")
    if pc(d,"h1") >= 15 and pc(d,"m5") > 0 and vol_spike(d,"h1") >= 5 and bp and bp >= 0.6:
        return "long"
def s_long_dip_bounce(d):       # mean reversion long
    if liq(d) < 20000: return None
    if pc(d,"h1") > 0 and pc(d,"m5") <= -6 and vol_spike(d,"h1") >= 3:
        return "long"
def s_short_blowoff(d):         # fade a parabolic m5 spike
    if liq(d) < 20000: return None
    if pc(d,"m5") >= 8 and vol_spike(d,"h1") >= 5:
        return "short"
def s_long_breakout(d):
    if liq(d) < 20000: return None
    bp = buy_pressure(d,"m5")
    if 5 <= pc(d,"h1") < 25 and pc(d,"m5") >= 2 and vol_spike(d,"h1") >= 4 and bp and bp >= 0.6:
        return "long"
def s_short_dump_continuation(d):   # momentum DOWN: already falling, keep falling
    if liq(d) < 20000: return None
    if pc(d,"h1") <= -10 and pc(d,"m5") <= -2 and vol_spike(d,"h1") >= 4:
        return "short"
def s_long_pump_continuation(d):    # buy strength, no rollover filter
    if liq(d) < 20000: return None
    if pc(d,"h1") >= 20 and pc(d,"m5") >= 1 and vol_spike(d,"h1") >= 6:
        return "long"

STRATS = {
    "short_pump_rollover(cur)": s_short_pump_rollover,
    "long_momentum":            s_long_momentum,
    "long_dip_bounce(revert)":  s_long_dip_bounce,
    "short_blowoff(fade)":      s_short_blowoff,
    "long_breakout":            s_long_breakout,
    "short_dump_continuation":  s_short_dump_continuation,
    "long_pump_continuation":   s_long_pump_continuation,
}

def resolve(series, t0, entry, side, tp_pct, stop_pct):
    """Walk forward from first snapshot after t0. Return net % (after cost) or None."""
    fut = [(t, p) for t, p in series if t > t0]
    if not fut: return None
    # entry fill = first future price (market on next tick)
    et, ep = fut[0]
    if ep <= 0: return None
    if side == "long":
        tp = ep * (1 + tp_pct/100); sl = ep * (1 - stop_pct/100)
    else:
        tp = ep * (1 - tp_pct/100); sl = ep * (1 + stop_pct/100)
    for t, p in fut[1:]:
        if t - et > MAX_HOLD_H*3600:
            gross = (p/ep - 1)*100 * (1 if side=="long" else -1)
            return gross - COST_PCT
        hit_tp = p >= tp if side=="long" else p <= tp
        hit_sl = p <= sl if side=="long" else p >= sl
        if hit_sl:   # stop checked first (conservative)
            return (-stop_pct) - COST_PCT
        if hit_tp:
            return tp_pct - COST_PCT
    # ran out of data: mark to last price
    p = fut[-1][1]
    gross = (p/ep - 1)*100 * (1 if side=="long" else -1)
    return gross - COST_PCT

def backtest(strat, timeline, rows_by_key, tp_pct, stop_pct):
    results = []
    for k, snaps in rows_by_key.items():
        series = timeline[k]
        open_until = -1e18
        for d in snaps:
            t = d.get("fetched_at", 0)
            if t < open_until: continue
            side = strat(d)
            if not side: continue
            net = resolve(series, t, d["price_usd"], side, tp_pct, stop_pct)
            if net is None: continue
            results.append(net)
            # block re-entry on this token until ~max hold passes
            open_until = t + MAX_HOLD_H*3600*0.25
    return results

def summarize(name, nets, stop_pct):
    if not nets:
        return f"{name:28s}  n=0"
    n = len(nets)
    wins = sum(1 for x in nets if x > 0)
    mean = statistics.mean(nets)
    total = sum(nets)
    exp_R = mean / stop_pct
    return (f"{name:28s}  n={n:5d}  win={wins/n*100:4.1f}%  "
            f"meanNet={mean:+6.2f}%  expR={exp_R:+5.2f}  totalNet={total:+8.1f}%")

if __name__ == "__main__":
    print(f"Loading {PATH} ...")
    rows, timeline = load()
    rows_by_key = collections.defaultdict(list)
    for d in rows:
        rows_by_key[f"{d.get('chain')}:{d.get('token_address')}"].append(d)
    print(f"{len(rows)} snaps, {len(rows_by_key)} tokens, cost={COST_PCT}% round trip\n")

    for tp, sl in [(5,10),(10,10),(8,5),(15,10),(3,3)]:
        print(f"=== TP {tp}% / STOP {sl}%  (max hold {MAX_HOLD_H}h) ===")
        for name, fn in STRATS.items():
            nets = backtest(fn, timeline, rows_by_key, tp, sl)
            print("  " + summarize(name, nets, sl))
        print()
