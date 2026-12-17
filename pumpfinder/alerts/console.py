"""Render an alert as a colored console quote using rich."""

from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from ..models import Candidate

console = Console()


def _price(v: float) -> str:
    if v == 0:
        return "0"
    if v >= 1:
        return f"${v:,.4f}"
    # show enough significant digits for tiny prices
    return f"${v:.8f}".rstrip("0").rstrip(".")


def _opt(v, suffix="", fmt="{:.0f}"):
    return (fmt.format(v) + suffix) if v is not None else "—"


def quote_text(c: Candidate) -> Text:
    p, pump, sec, plan = c.pair, c.pump, c.security, c.plan
    t = Text()

    side = plan.side.upper()
    t.append(f"{p.symbol}", style="bold cyan")
    t.append(f"  |  {p.chain}  |  {p.dex}\n", style="dim")
    t.append(f"score {c.score:.0f}/100", style="bold yellow")
    t.append(f"  |  PUMP-BEFORE-DUMP  |  {side}\n\n", style="bold red")

    move = pump.reasons[0] if pump.reasons else f"+{pump.price_pct:.1f}%"
    t.append(f"  Price            {_price(p.price_usd)}   ({move})\n")
    t.append(f"  Volume spike     {pump.vol_spike:.1f}x baseline\n")
    if pump.buy_pressure is not None:
        t.append(f"  Buy pressure     {pump.buy_pressure:.0%}\n")
    t.append(f"  Liquidity        ${p.liquidity_usd:,.0f}"
             f"   (LP locked: {_yn(sec.lp_locked)})\n")
    t.append(f"  Top-10 holders   {_opt(sec.top10_holders_pct, '%')}"
             f"{_warn(sec.top10_holders_pct, 50)}\n")
    if pump.pair_age_hours is not None:
        t.append(f"  Pair age         {pump.pair_age_hours:.0f}h\n")
    if sec.is_honeypot is not None or sec.sell_tax_pct is not None:
        t.append(f"  Honeypot         {_yn(sec.is_honeypot)}"
                 f"   sell tax {_opt(sec.sell_tax_pct, '%')}\n")

    t.append("\n  -- Suggested limit orders --", style="bold")
    t.append(f"  risk {plan.risk_pct:.1f}% (${plan.risk_amount:,.2f})"
             f"{'  [liq-capped]' if plan.capped_by_liquidity else ''}\n", style="dim")
    entry_label = "Entry (short)" if plan.side == "short" else "Entry (limit)"
    t.append(f"  {entry_label:<16} {_price(plan.entry)}\n")
    t.append(f"  Stop-loss        {_price(plan.stop)}"
             f"   ({(plan.stop/plan.entry-1)*100:+.1f}%)\n", style="red")
    t.append(f"  Position size    {plan.position_size:,.4g} {p.symbol}"
             f"  (~${plan.notional:,.0f})\n")
    tps = "  ".join(f"{o.label.upper()} {_price(o.price)} ({o.r_multiple:.1f}R)"
                    for o in plan.take_profits)
    t.append(f"  Take profit      {tps}\n", style="green")
    t.append(f"  Max loss         ~${plan.risk_amount:,.2f}  "
             f"({plan.risk_pct:.1f}% of deposit)\n", style="red")

    # Links — printed last so they're easy to grab/click.
    # For shorts, surface the perps URL first (that's where the trade lives).
    if c.cex_links or c.dex_url:
        t.append("\n  -- Trade / inspect --\n", style="bold")
        if plan.side == "short":
            order = ["bybit_perp", "bybit_spot"]
        else:
            order = ["bybit_spot", "bybit_perp"]
        labels = {"bybit_perp": "Bybit (perp)", "bybit_spot": "Bybit (spot)"}
        for i, key in enumerate(order):
            url = c.cex_links.get(key)
            if not url:
                continue
            style = f"bold cyan link {url}" if i == 0 else f"cyan link {url}"
            t.append(f"  {labels[key]:<16} ", style="")
            t.append(url + "\n", style=style)
        # any other CEX entries we didn't explicitly order
        for ex, url in c.cex_links.items():
            if ex in order:
                continue
            t.append(f"  {ex.capitalize():<16} ", style="")
            t.append(url + "\n", style=f"cyan link {url}")
        if c.dex_url:
            t.append("  DexScreener      ", style="")
            t.append(c.dex_url + "\n", style=f"dim link {c.dex_url}")
    return t


def render_quote(c: Candidate) -> None:
    console.print(Panel(quote_text(c), border_style="yellow", expand=False))


def _yn(v):
    if v is True:
        return "yes"
    if v is False:
        return "no"
    return "?"


def _warn(v, threshold):
    return "  (!)" if (v is not None and v > threshold) else ""
