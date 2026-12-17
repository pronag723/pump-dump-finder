"""CLI entry point.

    python -m pumpfinder                 # live advisory loop
    python -m pumpfinder backtest [file] # replay recorded snapshots
    python -m pumpfinder paper           # show paper-trading summary
    python -m pumpfinder --config x.yaml # use an alternate config
"""

from __future__ import annotations

import argparse
import asyncio
import sys

# Never crash on a glyph the host console can't encode (e.g. legacy Windows cp1251).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from .alerts import console
from .app import run_live
from .backtest import run_backtest
from .config import load_config
from .storage import PaperBook


def main() -> None:
    parser = argparse.ArgumentParser(prog="pumpfinder", description="Pump/Dump Finder")
    parser.add_argument("command", nargs="?", default="live",
                        choices=["live", "backtest", "paper"])
    parser.add_argument("file", nargs="?", help="snapshot file (backtest only)")
    parser.add_argument("--config", help="path to config.yaml")
    args = parser.parse_args()

    cfg = load_config(args.config)

    if args.command == "live":
        try:
            asyncio.run(run_live(cfg))
        except KeyboardInterrupt:
            console.print("\n[dim]stopped.[/]")
    elif args.command == "backtest":
        run_backtest(cfg, args.file)
    elif args.command == "paper":
        s = PaperBook(True).summary()
        console.print(f"Paper trading — open {s['open']} · pending {s['pending']} · "
                      f"closed {s['closed']} · wins {s['wins']} "
                      f"({s['win_rate']:.1f}%) · PnL ${s['pnl']:+,.2f}")


if __name__ == "__main__":
    main()
