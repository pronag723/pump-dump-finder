"""Build the committed backtest sample from a full snapshot recording.

The live recorder produces ~600k snapshots (≈370 MB for half a day of scanning),
which is past GitHub's 100 MB per-file limit and not something anyone should have
to clone. But a backtest you cannot re-run is just a claim, so the repository
ships a sample that reproduces the published result exactly.

The trick is that the backtest only ever touches two kinds of row:

  1. snapshots that can *trigger* a signal, and
  2. the later price history of whichever token triggered one.

So: find every token that ever pumped past a loose pre-filter, then keep that
token's **entire** timeline and drop everything else. The pre-filter is set well
below any usable signal threshold, so it is a superset of what any sane config
would trade — the sample is not tuned to one strategy.

    python scripts/make_sample.py data/snapshots.jsonl

Writes data/snapshots.sample.jsonl.gz.
"""

from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "data" / "snapshots.sample.jsonl.gz"

# Deliberately looser than any tradeable threshold (config uses h1 >= 20%).
PREFILTER_H1_PCT = 10.0
PREFILTER_LIQUIDITY_USD = 20_000.0


def _key(row: dict) -> str:
    return f"{row.get('chain')}:{row.get('token_address')}"


def select_tokens(src: Path) -> tuple[set[str], int]:
    """First pass: which tokens ever looked like a pump at all?"""
    keep: set[str] = set()
    total = 0
    with open(src, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            total += 1
            row = json.loads(line)
            h1 = (row.get("price_change") or {}).get("h1") or 0.0
            if h1 >= PREFILTER_H1_PCT and (row.get("liquidity_usd") or 0) >= PREFILTER_LIQUIDITY_USD:
                keep.add(_key(row))
    return keep, total


def write_sample(src: Path, out: Path, keep: set[str]) -> tuple[int, Counter]:
    """Second pass: copy every row belonging to a selected token."""
    per_token: Counter = Counter()
    written = 0
    out.parent.mkdir(exist_ok=True)
    with open(src, encoding="utf-8") as fh, gzip.open(out, "wt", encoding="utf-8") as gz:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            key = _key(row)
            if key not in keep:
                continue
            gz.write(line if line.endswith("\n") else line + "\n")
            per_token[key] += 1
            written += 1
    return written, per_token


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path, help="full snapshots.jsonl recording")
    parser.add_argument("-o", "--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    if not args.source.exists():
        raise SystemExit(f"no such file: {args.source}")

    print(f"Pass 1/2 — scanning {args.source} …")
    keep, total = select_tokens(args.source)
    print(f"  {total:,} snapshots, {len(keep)} tokens ever pumped "
          f"(h1 >= {PREFILTER_H1_PCT:.0f}%, liquidity >= ${PREFILTER_LIQUIDITY_USD:,.0f})")

    print("Pass 2/2 — writing sample …")
    written, per_token = write_sample(args.source, args.out, keep)
    size_mb = args.out.stat().st_size / 1e6
    print(f"  {written:,} snapshots ({written / total:.1%} of the recording) "
          f"-> {args.out.name}  {size_mb:.1f} MB")
    print(f"  median timeline length: "
          f"{sorted(per_token.values())[len(per_token) // 2]} snapshots/token")


if __name__ == "__main__":
    main()
