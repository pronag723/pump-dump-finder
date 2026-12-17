"""Sweep the REAL engine (detector->score->risk->_resolve) over exit configs,
with a round-trip cost added, to find a profitable long config that actually ships.
"""
import collections
import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run from anywhere

from pumpfinder.config import Config, load_config
from pumpfinder.detector import detect_pump
from pumpfinder.models import SecurityInfo
from pumpfinder.risk import build_plan
from pumpfinder.scoring import score_candidate
from pumpfinder.storage.state import SnapshotRecorder
from pumpfinder.backtest.runner import _default_source, _resolve

COST_R_PER_TRADE = None  # set per-run as cost% / stop%

base = load_config().raw
rows = SnapshotRecorder.load(_default_source())
rows.sort(key=lambda p: p.fetched_at)
timeline = collections.defaultdict(list)
for p in rows:
    if p.price_usd > 0:
        timeline[p.key].append((p.fetched_at, p.price_usd))

def run(overrides, cost_pct=0.6):
    data = copy.deepcopy(base)
    # apply dotted overrides
    for k, v in overrides.items():
        node = data; parts = k.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = v
    cfg = Config(data)
    min_alert = cfg.get("score.min_alert", 65)
    cooldown_s = cfg.get("cooldown", 1800)
    stop_pct = float(cfg.get("risk.stop_pct", 10.0))
    cost_R = cost_pct / stop_pct
    last = {}; Rs = []
    for p in rows:
        sig = detect_pump(p, cfg)
        if not sig.is_pump: continue
        if p.fetched_at - last.get(p.key, -1e18) < cooldown_s: continue
        score, _ = score_candidate(p, sig, SecurityInfo(source=""), cfg)
        if score < min_alert: continue
        last[p.key] = p.fetched_at
        plan = build_plan(p, cfg)
        o = _resolve(timeline[p.key], p.fetched_at, plan, cfg)
        if not o or o["outcome"] not in ("win", "loss"): continue
        Rs.append(o["r"] - cost_R)   # net of round-trip cost
    n = len(Rs)
    if not n: return (overrides, 0, 0, 0, 0)
    wins = sum(1 for r in Rs if r > 0)
    return (overrides, n, wins/n*100, sum(Rs)/n, sum(Rs))

configs = [
    {"risk.take_profit_r":[1.5], "risk.move_stop_to_be_after_tp1":False},
    {"risk.take_profit_r":[1.0], "risk.move_stop_to_be_after_tp1":False},
    {"risk.take_profit_r":[1.5,2.5], "risk.move_stop_to_be_after_tp1":False, "risk.tp_sizes":[0.5,0.5]},
    {"risk.take_profit_r":[1.0,1.5,2.5], "risk.move_stop_to_be_after_tp1":False},
    {"risk.take_profit_r":[1.0,1.5,2.5], "risk.move_stop_to_be_after_tp1":True},
    {"risk.take_profit_r":[1.5], "risk.move_stop_to_be_after_tp1":False, "risk.stop_pct":7.0},
    {"risk.take_profit_r":[2.0], "risk.move_stop_to_be_after_tp1":False, "risk.stop_pct":7.0},
    {"risk.take_profit_r":[1.5], "risk.move_stop_to_be_after_tp1":False, "risk.entry_pullback_pct":2.0},
]
print(f"{'config':70s}  n   win%   expR   totalR")
for c in configs:
    ov, n, win, exp, tot = run(c)
    label = ", ".join(f"{k.split('.')[-1]}={v}" for k,v in c.items())
    print(f"{label:70s} {n:3d} {win:5.1f}  {exp:+5.2f}  {tot:+7.1f}")
