"""Bybit spot universe + persistent Bybit-symbol -> DEX-pair mapping.

Goal: only scan coins that have a real CEX exit (so you can actually trade the
pump if it shows up on a DEX feed first).

Strategy:
  1. Once every `refresh_hours`, fetch Bybit's full spot instrument list
     (~600 base coins) — cheap, one HTTP call.
  2. Each cycle, rotate `rotate_per_cycle` Bybit base symbols through the
     DexScreener search endpoint and record the most-liquid matching token
     address per chain in `data/bybit_universe.json`.
  3. Each cycle, the DexScreener source bulk-resolves every cached address
     via the /tokens batch endpoint (30 addresses per call).

After roughly `total_symbols / rotate_per_cycle` cycles of warmup, every Bybit
coin is in the cache and gets fresh price/volume data every poll.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx

from ..config import ROOT
from ..models import Pair

BYBIT_INSTRUMENTS = "https://api.bybit.com/v5/market/instruments-info"
CACHE = ROOT / "data" / "bybit_universe.json"


class BybitUniverse:
    """Persistent rotation through Bybit's spot base coins."""

    def __init__(self, cfg, client: httpx.AsyncClient):
        self.client = client
        self.rotate_per_cycle = int(cfg.get(
            "sources.dexscreener.bybit_universe.rotate_per_cycle", 30))
        self.refresh_hours = float(cfg.get(
            "sources.dexscreener.bybit_universe.refresh_hours", 12))
        self.quote_filter = set(cfg.get(
            "sources.dexscreener.bybit_universe.quote_coins",
            ["USDT", "USDC"]) or [])

        self.symbols: list[str] = []        # ordered list of Bybit base coins
        self.dex_pairs: dict[str, list[dict]] = {}  # symbol -> [{chain, address}]
        # symbol -> preferred quote coin (USDT preferred, else USDC, ...)
        self.quote_for: dict[str, str] = {}
        self.cursor: int = 0
        self.last_refresh: float = 0.0
        self._load()

    # ── persistence ─────────────────────────────────────────
    def _load(self) -> None:
        if not CACHE.exists():
            return
        try:
            d = json.loads(CACHE.read_text("utf-8"))
            self.symbols = list(d.get("symbols", []))
            self.dex_pairs = dict(d.get("dex_pairs", {}))
            self.quote_for = dict(d.get("quote_for", {}))
            self.cursor = int(d.get("cursor", 0))
            self.last_refresh = float(d.get("last_refresh", 0.0))
        except (ValueError, OSError):
            pass

    def _save(self) -> None:
        CACHE.parent.mkdir(exist_ok=True)
        CACHE.write_text(json.dumps({
            "symbols": self.symbols,
            "dex_pairs": self.dex_pairs,
            "quote_for": self.quote_for,
            "cursor": self.cursor,
            "last_refresh": self.last_refresh,
        }), "utf-8")

    # ── bootstrap & rotation ────────────────────────────────
    async def ensure_bootstrapped(self) -> None:
        stale = (time.time() - self.last_refresh) > self.refresh_hours * 3600
        if self.symbols and not stale:
            return
        symbols = await self._fetch_bybit_spot()
        if not symbols:
            return
        # preserve cache for symbols still listed; drop ones Bybit delisted
        listed = set(symbols)
        self.dex_pairs = {s: v for s, v in self.dex_pairs.items() if s in listed}
        self.symbols = symbols
        self.last_refresh = time.time()
        self.cursor = self.cursor % len(self.symbols) if self.symbols else 0
        self._save()

    async def _fetch_bybit_spot(self) -> list[str]:
        try:
            r = await self.client.get(
                BYBIT_INSTRUMENTS, params={"category": "spot"}, timeout=20)
            r.raise_for_status()
            data = r.json() or {}
        except (httpx.HTTPError, ValueError):
            return []
        out, seen = [], set()
        # USDT is the deepest book on Bybit — always prefer it when both exist.
        prio = {"USDT": 0, "USDC": 1, "BTC": 2, "ETH": 3}
        for inst in (data.get("result") or {}).get("list", []) or []:
            if inst.get("status") != "Trading":
                continue
            quote = inst.get("quoteCoin") or ""
            if self.quote_filter and quote not in self.quote_filter:
                continue
            base = (inst.get("baseCoin") or "").strip()
            if not base:
                continue
            # keep the highest-priority quote we've seen for this base
            cur = self.quote_for.get(base)
            if cur is None or prio.get(quote, 99) < prio.get(cur, 99):
                self.quote_for[base] = quote
            if base not in seen:
                seen.add(base)
                out.append(base)
        return out

    # ── outputs ─────────────────────────────────────────────
    def bybit_spot_url(self, symbol: str) -> str | None:
        """Bybit spot trade URL for a known base coin, or None."""
        if symbol not in self.quote_for:
            return None
        return f"https://www.bybit.com/trade/spot/{symbol}/{self.quote_for[symbol]}"

    def bybit_perp_url(self, symbol: str) -> str | None:
        """Bybit USDT-margined perp URL — used for shorting.

        Not all spot-listed coins have a perp; the page gracefully shows what's
        available. Always paired with the spot URL so the user can pick.
        """
        if symbol not in self.quote_for:
            return None
        return f"https://www.bybit.com/trade/usdt/{symbol}USDT"

    def next_search_batch(self) -> list[str]:
        """Return the next N base-coin symbols to resolve via DexScreener search."""
        if not self.symbols:
            return []
        n = min(self.rotate_per_cycle, len(self.symbols))
        batch, total = [], len(self.symbols)
        for i in range(n):
            batch.append(self.symbols[(self.cursor + i) % total])
        self.cursor = (self.cursor + n) % total
        return batch

    def record(self, symbol: str, pairs: list[Pair]) -> None:
        """Save the most-liquid DexScreener pair per chain for a Bybit symbol."""
        if not pairs:
            return
        # only keep pairs whose symbol genuinely matches (avoid "BTC" → random "BTC2.0")
        matches = [p for p in pairs if p.symbol.upper() == symbol.upper()]
        if not matches:
            return
        best_by_chain: dict[str, Pair] = {}
        for p in matches:
            cur = best_by_chain.get(p.chain)
            if cur is None or p.liquidity_usd > cur.liquidity_usd:
                best_by_chain[p.chain] = p
        self.dex_pairs[symbol] = [
            {"chain": p.chain, "address": p.token_address}
            for p in best_by_chain.values()
        ]

    def cached_ids(self) -> list[str]:
        """All known 'chain:address' identifiers across the cached universe."""
        ids: list[str] = []
        for entries in self.dex_pairs.values():
            for e in entries:
                ids.append(f"{e['chain']}:{e['address']}")
        return ids

    def stats(self) -> dict:
        return {
            "total_symbols": len(self.symbols),
            "resolved_symbols": len(self.dex_pairs),
            "addresses": sum(len(v) for v in self.dex_pairs.values()),
            "cursor": self.cursor,
        }

    def flush(self) -> None:
        self._save()
