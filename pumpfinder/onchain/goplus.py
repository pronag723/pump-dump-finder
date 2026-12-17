"""GoPlus Security API provider — free, no key.

Provides honeypot / tax / LP-lock / mint-authority / holder-concentration signals
for EVM chains and Solana. Fields are best-effort; missing data returns None.
"""

from __future__ import annotations

import httpx

from ..models import Pair, SecurityInfo
from .base import SecurityProvider

API = "https://api.gopluslabs.io/api/v1"

# DexScreener chain id -> GoPlus EVM chain id
EVM_CHAINS = {
    "ethereum": "1",
    "bsc": "56",
    "base": "8453",
    "arbitrum": "42161",
    "polygon": "137",
    "optimism": "10",
    "avalanche": "43114",
    "fantom": "250",
    "cronos": "25",
}


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _b(v):
    """GoPlus uses '1'/'0' strings for booleans."""
    if v in ("1", 1, True):
        return True
    if v in ("0", 0, False):
        return False
    return None


class GoPlusProvider(SecurityProvider):
    name = "goplus"

    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def check(self, pair: Pair) -> SecurityInfo:
        if pair.chain == "solana":
            return await self._solana(pair.token_address)
        chain_id = EVM_CHAINS.get(pair.chain)
        if chain_id:
            return await self._evm(chain_id, pair.token_address)
        return SecurityInfo(source="")

    async def _evm(self, chain_id: str, addr: str) -> SecurityInfo:
        url = f"{API}/token_security/{chain_id}"
        try:
            r = await self.client.get(url, params={"contract_addresses": addr}, timeout=20)
            r.raise_for_status()
            result = (r.json() or {}).get("result") or {}
        except (httpx.HTTPError, ValueError):
            return SecurityInfo(source="")

        d = result.get(addr.lower()) or (next(iter(result.values()), None))
        if not d:
            return SecurityInfo(source="")

        # top-10 holder concentration
        holders = d.get("holders") or []
        top10 = sum((_f(h.get("percent")) or 0.0) for h in holders[:10]) * 100

        # LP lock: fraction of LP held in locked/burned positions
        lp = d.get("lp_holders") or []
        locked_frac = sum(
            (_f(h.get("percent")) or 0.0)
            for h in lp
            if _b(h.get("is_locked")) or str(h.get("tag", "")).lower() in ("burn", "locked")
        )
        lp_locked = (locked_frac > 0.5) if lp else None

        return SecurityInfo(
            is_honeypot=_b(d.get("is_honeypot")),
            buy_tax_pct=(lambda x: x * 100 if x is not None else None)(_f(d.get("buy_tax"))),
            sell_tax_pct=(lambda x: x * 100 if x is not None else None)(_f(d.get("sell_tax"))),
            lp_locked=lp_locked,
            mintable=_b(d.get("is_mintable")),
            holder_count=int(d["holder_count"]) if str(d.get("holder_count", "")).isdigit() else None,
            top10_holders_pct=round(top10, 2) if holders else None,
            source=self.name,
        )

    async def _solana(self, addr: str) -> SecurityInfo:
        url = f"{API}/solana/token_security"
        try:
            r = await self.client.get(url, params={"contract_addresses": addr}, timeout=20)
            r.raise_for_status()
            result = (r.json() or {}).get("result") or {}
        except (httpx.HTTPError, ValueError):
            return SecurityInfo(source="")

        d = result.get(addr) or (next(iter(result.values()), None))
        if not d:
            return SecurityInfo(source="")

        holders = d.get("holders") or []
        top10 = sum((_f(h.get("percent")) or 0.0) for h in holders[:10]) * 100
        mintable = _b((d.get("mintable") or {}).get("status"))
        total_holders = d.get("total_holders") or d.get("holder_count")

        return SecurityInfo(
            is_honeypot=None,  # not reported for Solana
            lp_locked=None,
            mintable=mintable,
            holder_count=int(total_holders) if str(total_holders).isdigit() else None,
            top10_holders_pct=round(top10, 2) if holders else None,
            source=self.name,
        )
