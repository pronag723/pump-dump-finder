"""The live polling loop: discover -> fetch -> detect -> secure -> score -> size -> alert."""

from __future__ import annotations

import asyncio
import datetime as dt
import time

import httpx

from .alerts import console, deliver_webhooks, render_quote
from .config import Config
from .detector import detect_pump
from .models import Candidate
from .onchain import build_provider
from .risk import build_plan
from .scoring import passes_filters, score_candidate
from .sources import build_sources
from .storage import Cooldown, PaperBook, SnapshotRecorder

USER_AGENT = "pump-dump-finder/0.1 (+console advisory tool)"


async def run_live(cfg: Config) -> None:
    poll = int(cfg.get("poll_interval", 60))
    min_alert = cfg.get("score.min_alert", 65)

    cooldown = Cooldown(int(cfg.get("cooldown", 1800)))
    recorder = SnapshotRecorder(cfg.get("modes.record_snapshots", False))
    paper = PaperBook(cfg.get("modes.paper_trading", False), cfg)

    # trust_env=False: ignore HTTP(S)_PROXY / ALL_PROXY env vars. The data APIs are
    # reachable directly, and a system SOCKS proxy (common on Windows) makes httpx
    # die on startup because it can't parse the scheme.
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, trust_env=False) as client:
        sources = build_sources(cfg, client)
        security = build_provider(cfg, client)
        if not sources:
            console.print("[red]No data sources enabled.[/] Enable one in config.yaml.")
            return

        console.print(f"[bold green]Pump/Dump Finder[/] running — "
                      f"polling every {poll}s, alert score ≥ {min_alert}. Ctrl+C to stop.\n")

        while True:
            t0 = time.time()
            try:
                await _cycle(cfg, sources, security, cooldown, recorder, paper, client, min_alert)
            except Exception as e:  # keep the loop alive on transient errors
                console.print(f"[red]cycle error:[/] {e}")
            elapsed = time.time() - t0
            await asyncio.sleep(max(1.0, poll - elapsed))


async def _cycle(cfg, sources, security, cooldown, recorder, paper, client, min_alert) -> None:
    # 1. discover + fetch from every source
    pairs = []
    for src in sources:
        ids = await src.discover()
        if ids:
            pairs.extend(await src.fetch_pairs(ids))

    recorder.record(pairs)
    paper.update(pairs)   # advance any open paper positions on fresh prices

    stamp = dt.datetime.now().strftime("%H:%M:%S")
    if not pairs:
        console.print(f"[dim]{stamp}  scanned 0 pairs (sources returned nothing this cycle)[/]")
        return

    # 2. detect pumps
    pumped_all = [(p, detect_pump(p, cfg)) for p in pairs]
    pumped = [(p, s) for p, s in pumped_all if s.is_pump]
    on_cooldown = sum(1 for p, s in pumped if not cooldown.ready(p.key))
    pumped = [(p, s) for p, s in pumped if cooldown.ready(p.key)]

    alerts = 0
    skipped = 0
    best_score = None   # (score, symbol) of the strongest candidate that didn't alert
    for pair, pump in pumped:
        # 3. on-chain safety gate
        sec = await security.check(pair)
        ok, reason = passes_filters(sec, cfg)
        if not ok:
            console.print(f"[dim]  skip {pair.symbol} ({pair.chain}): {reason}[/]")
            skipped += 1
            continue

        # 4. score
        score, breakdown = score_candidate(pair, pump, sec, cfg)
        if score < min_alert:
            if best_score is None or score > best_score[0]:
                best_score = (score, pair.symbol)
            continue

        # 5. size the trade and 6. alert
        plan = build_plan(pair, cfg)
        cex_links: dict[str, str] = {}
        for src in sources:
            getter = getattr(src, "cex_links", None)
            if callable(getter):
                cex_links.update(getter(pair.symbol))
        dex_url = (
            f"https://dexscreener.com/{pair.chain}/{pair.pair_address}"
            if pair.pair_address else ""
        )
        cand = Candidate(pair=pair, pump=pump, security=sec, score=score,
                         score_breakdown=breakdown, plan=plan,
                         cex_links=cex_links, dex_url=dex_url)
        render_quote(cand)
        await deliver_webhooks(cand, cfg, client)
        paper.open_from(cand)
        cooldown.mark(pair.key)
        alerts += 1

    # heartbeat — always print something so the loop never looks hung/dead
    bits = [f"{stamp}  scanned {len(pairs)} pairs",
            f"{sum(1 for _, s in pumped_all if s.is_pump)} pumping"]
    for src in sources:
        stats = getattr(src, "universe_stats", lambda: None)()
        if stats:
            bits.append(
                f"bybit universe {stats['resolved_symbols']}/{stats['total_symbols']}"
            )
    if on_cooldown:
        bits.append(f"{on_cooldown} on cooldown")
    if skipped:
        bits.append(f"{skipped} filtered out")
    if best_score:
        bits.append(f"best {best_score[1]} scored {best_score[0]:.0f}/100 (need {min_alert})")
    bits.append(f"{alerts} alert{'s' if alerts != 1 else ''}")
    console.print("[dim]" + "  |  ".join(bits) + "[/]")

    if paper.enabled and alerts:
        s = paper.summary()
        console.print(f"[dim]paper: {s['open']} open | {s['closed']} closed | "
                      f"win {s['win_rate']:.0f}% | PnL ${s['pnl']:+,.2f}[/]")
