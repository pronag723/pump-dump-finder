"""DexScreener price source — free, no API key.

Discovers candidates from three feeds and merges them:
  1. token-boosts (top + latest)              ~60 tokens
  2. token-profiles (latest)                  ~30 tokens
  3. search by configurable queries           up to ~30 pairs per query

The search endpoint returns full pair data, so we cache those snapshots and
short-circuit the per-token resolve step for pairs we already have.
"""

from __future__ import annotations

import asyncio
import time
from typing import List

import httpx

from ..models import Pair
from .base import PriceSource
from .bybit_universe import BybitUniverse

BASE = "https://api.dexscreener.com"
BOOSTS_TOP = f"{BASE}/token-boosts/top/v1"
BOOSTS_LATEST = f"{BASE}/token-boosts/latest/v1"
PROFILES_LATEST = f"{BASE}/token-profiles/latest/v1"
TOKENS = f"{BASE}/latest/dex/tokens/"       # + comma-separated addresses (<=30)
SEARCH = f"{BASE}/latest/dex/search"        # ?q=<query>

# Reasonable default search queries: the most common quote assets across the
# enabled chains. Each query returns up to ~30 top pairs by liquidity.
DEFAULT_QUERIES = ["SOL", "WETH", "WBNB", "USDC", "USDT"]


def _f(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


class DexScreenerSource(PriceSource):
    name = "dexscreener"

    def __init__(self, cfg, client: httpx.AsyncClient):
        self.cfg = cfg
        self.client = client
        self.chains = set(cfg.get("sources.dexscreener.chains", []) or [])
        self.use_trending = cfg.get("sources.dexscreener.use_trending", True)
        self.watchlist = cfg.get("sources.dexscreener.watchlist", []) or []
        self.search_queries = (
            cfg.get("sources.dexscreener.search_queries", DEFAULT_QUERIES)
            or []
        )
        # min liquidity to keep a search-discovered pair (pre-filter)
        self.search_min_liq = float(
            cfg.get("sources.dexscreener.search_min_liquidity_usd", 20000)
        )
        # how many pairs to retain per search query, ranked by liquidity
        self.search_top_per_query = int(
            cfg.get("sources.dexscreener.search_top_per_query", 30)
        )
        # cache populated by discover() to skip redundant /tokens calls
        self._cache: dict[str, Pair] = {}

        # Bybit universe (optional) — restricts the scan to coins listed on
        # Bybit so any pump signal has a real CEX exit.
        self.bybit = (
            BybitUniverse(cfg, client)
            if cfg.get("sources.dexscreener.bybit_universe.enabled", False)
            else None
        )

    # ── discovery ────────────────────────────────────────────
    async def discover(self) -> List[str]:
        self._cache.clear()
        ids: list[str] = list(self.watchlist)

        # 0. Bybit universe → emit every cached address + advance the rotation
        if self.bybit is not None:
            await self.bybit.ensure_bootstrapped()
            # rotate the next batch of Bybit base coins through search and
            # record their resolved DEX addresses into the persistent cache
            batch = self.bybit.next_search_batch()
            if batch:
                results = await asyncio.gather(
                    *(self._search(sym) for sym in batch),
                    return_exceptions=True,
                )
                for sym, res in zip(batch, results):
                    if isinstance(res, list):
                        self.bybit.record(sym, res)
                        for p in res:
                            cur = self._cache.get(p.token_address)
                            if cur is None or p.liquidity_usd > cur.liquidity_usd:
                                self._cache[p.token_address] = p
                self.bybit.flush()
            ids.extend(self.bybit.cached_ids())

        # 1. boosts + profiles → token-address only feeds
        if self.use_trending:
            for url in (BOOSTS_TOP, BOOSTS_LATEST, PROFILES_LATEST):
                ids.extend(await self._token_addr_feed(url))

        # 2. search queries → full pair snapshots, cached
        if self.search_queries:
            results = await asyncio.gather(
                *(self._search(q) for q in self.search_queries),
                return_exceptions=True,
            )
            for res in results:
                if isinstance(res, list):
                    for p in res:
                        cur = self._cache.get(p.token_address)
                        if cur is None or p.liquidity_usd > cur.liquidity_usd:
                            self._cache[p.token_address] = p
                            ids.append(f"{p.chain}:{p.token_address}")

        # de-dupe, preserve order
        seen, out = set(), []
        for i in ids:
            if i not in seen:
                seen.add(i)
                out.append(i)
        return out

    async def _token_addr_feed(self, url: str) -> list[str]:
        try:
            r = await self.client.get(url, timeout=15)
            r.raise_for_status()
            items = r.json() or []
        except (httpx.HTTPError, ValueError):
            return []
        out = []
        for item in items:
            chain = item.get("chainId", "")
            addr = item.get("tokenAddress", "")
            if not addr:
                continue
            if self.chains and chain not in self.chains:
                continue
            out.append(f"{chain}:{addr}")
        return out

    async def _search(self, query: str) -> list[Pair]:
        try:
            r = await self.client.get(SEARCH, params={"q": query}, timeout=20)
            r.raise_for_status()
            data = r.json() or {}
        except (httpx.HTTPError, ValueError):
            return []
        raw_pairs = data.get("pairs") or []
        parsed: list[Pair] = []
        for raw in raw_pairs:
            p = self._parse(raw)
            if p is None:
                continue
            if self.chains and p.chain not in self.chains:
                continue
            if p.liquidity_usd < self.search_min_liq:
                continue
            parsed.append(p)
        # keep the top N by liquidity for this query
        parsed.sort(key=lambda x: x.liquidity_usd, reverse=True)
        return parsed[: self.search_top_per_query]

    # ── fetch ────────────────────────────────────────────────
    async def fetch_pairs(self, ids: List[str]) -> List[Pair]:
        # ids already resolved by the search cache don't need a /tokens call
        cached, to_resolve = [], []
        for i in ids:
            addr = i.split(":", 1)[-1]
            if addr in self._cache:
                cached.append(self._cache[addr])
            else:
                to_resolve.append(addr)

        pairs: list[Pair] = list(cached)
        for batch in _chunks(to_resolve, 30):
            try:
                r = await self.client.get(TOKENS + ",".join(batch), timeout=20)
                r.raise_for_status()
                data = r.json() or {}
            except (httpx.HTTPError, ValueError):
                continue
            best: dict[str, Pair] = {}
            for raw in data.get("pairs") or []:
                p = self._parse(raw)
                if p is None:
                    continue
                if self.chains and p.chain not in self.chains:
                    continue
                cur = best.get(p.token_address)
                if cur is None or p.liquidity_usd > cur.liquidity_usd:
                    best[p.token_address] = p
            pairs.extend(best.values())

        # final de-dupe across cache + resolved by token address (keep most liquid)
        merged: dict[str, Pair] = {}
        for p in pairs:
            cur = merged.get(p.token_address)
            if cur is None or p.liquidity_usd > cur.liquidity_usd:
                merged[p.token_address] = p
        return list(merged.values())

    # ── introspection ────────────────────────────────────────
    def universe_stats(self) -> dict | None:
        return self.bybit.stats() if self.bybit is not None else None

    def cex_links(self, symbol: str) -> dict[str, str]:
        """Return {exchange_name: trade_url} for known CEX listings.

        Emits both Bybit spot (for longs) and Bybit perps (for shorts) when the
        coin is in the universe. The renderer picks which to highlight based on
        the trade side.
        """
        out: dict[str, str] = {}
        if self.bybit is not None:
            spot = self.bybit.bybit_spot_url(symbol)
            perp = self.bybit.bybit_perp_url(symbol)
            if spot:
                out["bybit_spot"] = spot
            if perp:
                out["bybit_perp"] = perp
        return out

    # ── parsing ──────────────────────────────────────────────
    def _parse(self, raw: dict) -> Pair | None:
        base = raw.get("baseToken") or {}
        addr = base.get("address")
        if not addr:
            return None
        return Pair(
            chain=raw.get("chainId", ""),
            dex=raw.get("dexId", ""),
            pair_address=raw.get("pairAddress", ""),
            token_address=addr,
            symbol=base.get("symbol", "?"),
            name=base.get("name", ""),
            price_usd=_f(raw.get("priceUsd")),
            price_change={k: _f(v) for k, v in (raw.get("priceChange") or {}).items()},
            volume={k: _f(v) for k, v in (raw.get("volume") or {}).items()},
            txns=raw.get("txns") or {},
            liquidity_usd=_f((raw.get("liquidity") or {}).get("usd")),
            fdv=_f(raw.get("fdv")),
            market_cap=_f(raw.get("marketCap")),
            pair_created_at_ms=int(raw.get("pairCreatedAt") or 0),
            source=self.name,
            fetched_at=time.time(),
        )


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i : i + n]
