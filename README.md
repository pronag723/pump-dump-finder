# Pump/Dump Finder

A price spike looks different when you can replay the minutes leading up to it. This scanner records price and volume changes on decentralized exchanges and lets you test the same detection rules on saved snapshots.

[![CI](https://github.com/pronag723/pump-dump-finder/actions/workflows/ci.yml/badge.svg)](https://github.com/pronag723/pump-dump-finder/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

The pipeline: pull live pairs from DexScreener → detect pumps against each pair's
*own* volume baseline → screen the contract for honeypots and whale concentration
→ score the setup 0–100 → size a position so the worst case is a fixed percentage
of the deposit → print the orders. Execution is deliberately unimplemented.

> ⚠️ **Not financial advice, and not a strategy you should trade.** The
> measured edge below rests on 43 resolved trades over twelve hours. That is a
> hint, not evidence. The honest summary is at the bottom.

---

## Reproduce the backtest in two commands

```bash
pip install -r requirements.txt
python -m pumpfinder backtest
```

```
Loaded 27528 snapshots from snapshots.sample.jsonl.gz
         Backtest results
┌─────────────────────┬──────────┐
│ Metric              │    Value │
├─────────────────────┼──────────┤
│ Signals taken       │       46 │
│ Resolved (win/loss) │       43 │
│ Wins                │       21 │
│ Win rate            │    48.8% │
│ Total R             │   +16.5R │
│ Total PnL           │ $+116.01 │
│ Open/unresolved     │        3 │
│ Cancelled (no fill) │        0 │
└─────────────────────┴──────────┘
```

No API key, no config, no arguments. Those numbers come from a **real recording**
of the live scanner — 600,713 pair snapshots captured over ~12.6 hours of
scanning — and `tests/test_published_result.py` asserts them, so this README
cannot quietly go stale.

<details>
<summary>Why the committed recording is 2 MB and not 370 MB</summary>

The full recording is past GitHub's 100 MB file limit. But the backtest only ever
reads two kinds of row: snapshots that can *trigger* a signal, and the later price
history of whichever token triggered one. So `scripts/make_sample.py` finds every
token that ever pumped past a deliberately loose pre-filter (h1 ≥ 10%, well below
any tradeable threshold, so the sample isn't tuned to one strategy) and keeps that
token's entire timeline:

```
600,713 snapshots, 94 tokens ever pumped
27,528 snapshots (4.6% of the recording) -> snapshots.sample.jsonl.gz  2.3 MB
```

4.6% of the rows, gzipped, **identical results to the last cent**. A backtest you
cannot re-run is a claim, not a result.

</details>

---

## What the detector actually looks for

A pump is a price move *backed by participation*, so the volume spike is measured
against **the pair's own 24-hour hourly average**, not an absolute dollar number.
A $50k hour is nothing for one token and a 20× climax for another.

```
DexScreener  ──►  detect_pump  ──►  GoPlus screen  ──►  score 0-100  ──►  size  ──►  orders
                       │                  │                                 │
              price move, volume     honeypot, taxes,              fixed risk budget,
              spike vs baseline,     LP lock, top-10               liquidity-capped
              buy pressure, age      concentration
```

| Gate | Default | Why |
|---|---|---|
| `min_price_pct` | 20% over h1 | Below that it's noise |
| `min_vol_spike` | 6× hourly baseline | Price without volume is a wick |
| `min_buy_pressure` | 55% of txns are buys | Net buying, not churn |
| `min_liquidity_usd` | $20k | Thin pools give unreliable prices and worse fills |
| `require_continuation` | m5 ≥ +1% | See below |

**The continuation gate is the whole strategy.** The original thesis was to
*short* the pump — pumps dump, so fade them. The bake-off says that is wrong:

```
=== TP 15% / STOP 10% (max hold 6.0h, after 0.6% round-trip cost) ===
  short_pump_rollover      n=46  win=39.1%  expR=-0.08  totalNet= -37.6%
  short_blowoff(fade)      n=62  win=40.3%  expR=-0.07  totalNet= -45.7%
  short_dump_continuation  n=27  win=33.3%  expR=-0.20  totalNet= -55.1%
  long_momentum            n=35  win=48.6%  expR=+0.13  totalNet= +45.2%
  long_dip_bounce(revert)  n=50  win=48.0%  expR=+0.14  totalNet= +71.6%
  long_pump_continuation   n=56  win=50.0%  expR=+0.20  totalNet=+113.5%
```

Every short variant lost money. Every long variant made some. So the shipped
config buys confirmed strength instead — and the detector gained a gate that only
fires while the move is *still rising* on the 5-minute window, because catching
the knife is what killed the short.

Re-run it yourself:

```bash
python research/analyze_strategies.py
```

Two more things that only showed up in testing, both now defaults:

- **Market entry, not limit.** A limit order at the signal price only fills if
  price comes back to you — which, for a momentum entry, means it only fills when
  you were wrong. The limit version erased the edge entirely.
- **No breakeven trail.** Moving the stop to breakeven after TP1 raises the win
  rate (48.8% → 53.5%) and *lowers* expectancy (+0.32R → +0.18R per trade). It
  chops the winners that pay for everything.

---

## Position sizing

The stop defines the loss; size is derived from it, never the other way round:

```
risk_amount   = deposit × max_risk_pct / 100      ($300 × 2% = $6)
per_unit_risk = |stop − entry|
position_size = risk_amount / per_unit_risk
```

A wider stop therefore buys a *smaller* position, never more risk — including
across a multi-rung grid, which is sized off the average fill with one stop beyond
the whole grid so the grid's *aggregate* worst case is still the same $6. Notional
is then capped to 1% of pool liquidity, because a size you cannot fill without
moving the market is a fantasy.

`tests/test_sizing.py` asserts the invariant across both directions, three stop
widths, grid and non-grid: **if the stop is hit, the loss equals the budget.**

---

## Usage

```bash
python -m pumpfinder                    # live advisory loop
python -m pumpfinder backtest [file]    # replay a recording (defaults to the sample)
python -m pumpfinder paper              # paper-trading summary
python -m pumpfinder --config my.yaml   # alternate config
```

Everything is configured in `config.example.yaml`, which is the file the published
backtest was run with — copy it to `config.yaml` to change anything. Secrets, if
you enable optional alert delivery, go in `.env`.

| Section | What it controls |
|---|---|
| `deposit`, `max_risk_pct` | The risk budget everything else is derived from |
| `sources.dexscreener` | Chains, search queries, liquidity pre-filter, watchlist |
| `sources.dexscreener.bybit_universe` | Only watch coins with a real CEX exit on Bybit |
| `onchain.filters` | Hard safety gate — honeypot, taxes, LP lock, whale concentration |
| `pump`, `setups.aplus` | Detection thresholds; A+ mode takes only climax setups |
| `score.weights` | Relative weight of each scoring signal |
| `risk` | Side, entry type, stop, TP ladder, scale-out, grid, liquidity cap |
| `modes` | Snapshot recording and paper trading |
| `execution` | Present, documented, and permanently `false` |

The scanner needs **no API keys**. DexScreener and GoPlus are both free and
unauthenticated.

---

## Safety screening

Before anything is suggested, the contract is screened through GoPlus:

- **Honeypot** — tokens you can buy and cannot sell. Always dropped.
- **Buy/sell tax** — a 99% sell tax is a honeypot with extra steps.
- **LP lock** and **mint authority** — optional hard filters, off by default.
- **Top-10 holder concentration** — dropped above 90%, and *raises* the score
  below that, because concentration is exactly what makes the reversal sharp.

Unknown is treated as unknown: missing on-chain data scores a neutral 50 and never
blocks a candidate. Absence of evidence isn't evidence of a rug.

---

## Development

```bash
pip install -r requirements.txt pytest
python -m pytest
```

```
81 passed in 1.45s
```

```
pumpfinder/
├── sources/      DexScreener adapter, Bybit-listed universe cache
├── detector/     pump gates, volume-spike maths          ← tests/test_detector.py
├── onchain/      GoPlus security screen
├── scoring/      0-100 score + the hard safety filter     ← tests/test_scoring.py
├── risk/         position sizing, grid, liquidity cap     ← tests/test_sizing.py
├── backtest/     forward trade resolution                 ← tests/test_backtest.py
├── storage/      snapshot recorder, paper book, cooldown
└── alerts/       console tables, webhook delivery
research/         the strategy bake-off and the config sweep
scripts/          make_sample.py — builds the committed recording
```

---

## The honest version

- **43 resolved trades over 12.6 hours.** Nowhere near enough to call anything an
  edge. A single different market day could flip the sign.
- **Win rate is 48.8% — below half.** The positive expectancy comes entirely from
  the winners running further than the losers. That is a real way to make money
  and a miserable one to sit through.
- **The headline +16.5R ignores trading costs.** The cost-aware sweep in
  `research/sweep_real.py` puts the same config at **+13.9R** after a 0.6%
  round-trip. Use that number.
- **The bake-off was run on the same data the config was tuned on.** That is
  in-sample fitting, and the correct discount for it is large.
- **This is a scanner and a risk calculator, not a trading bot.** `execution` is
  in the config, documented, and wired to nothing.

## License

[MIT](LICENSE).
