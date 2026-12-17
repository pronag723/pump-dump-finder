"""Optional alert delivery to Telegram / Discord."""

from __future__ import annotations

import httpx

from ..config import env
from ..models import Candidate


def _plain(c: Candidate) -> str:
    p, plan = c.pair, c.plan
    tps = ", ".join(f"{o.label.upper()} {o.price:.8g} ({o.r_multiple:.1f}R)"
                    for o in plan.take_profits)
    links = []
    if plan.side == "short" and c.cex_links.get("bybit_perp"):
        links.append(f"Bybit perp (short): {c.cex_links['bybit_perp']}")
    if c.cex_links.get("bybit_spot"):
        links.append(f"Bybit spot: {c.cex_links['bybit_spot']}")
    if plan.side != "short" and c.cex_links.get("bybit_perp"):
        links.append(f"Bybit perp: {c.cex_links['bybit_perp']}")
    if c.dex_url:
        links.append(f"Chart: {c.dex_url}")
    link_block = ("\n" + "\n".join(links)) if links else ""
    return (
        f"🚀 {p.symbol} ({p.chain}) score {c.score:.0f}/100\n"
        f"Price {p.price_usd:.8g}  +{c.pump.price_pct:.1f}%  vol {c.pump.vol_spike:.1f}x\n"
        f"Liquidity ${p.liquidity_usd:,.0f}  top10 "
        f"{c.security.top10_holders_pct if c.security.top10_holders_pct is not None else '?'}%\n"
        f"Entry {plan.entry:.8g} | Stop {plan.stop:.8g} | {tps}\n"
        f"Size ~${plan.notional:,.0f}  risk {plan.risk_pct:.1f}% (${plan.risk_amount:,.2f})"
        f"{link_block}"
    )


async def deliver_webhooks(c: Candidate, cfg, client: httpx.AsyncClient) -> None:
    msg = _plain(c)
    if cfg.get("alerts.telegram", False):
        token, chat = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
        if token and chat:
            try:
                await client.post(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    json={"chat_id": chat, "text": msg},
                    timeout=15,
                )
            except httpx.HTTPError:
                pass
    if cfg.get("alerts.discord", False):
        url = env("DISCORD_WEBHOOK_URL")
        if url:
            try:
                await client.post(url, json={"content": msg}, timeout=15)
            except httpx.HTTPError:
                pass
