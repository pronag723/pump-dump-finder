"""Shared data structures passed between pipeline stages."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Pair:
    """A normalised trading-pair snapshot from any price source."""

    chain: str
    dex: str
    pair_address: str
    token_address: str
    symbol: str
    name: str
    price_usd: float
    # Percent price change per window (e.g. {"m5": 3.1, "h1": 38.0, ...})
    price_change: dict = field(default_factory=dict)
    # Volume in USD per window.
    volume: dict = field(default_factory=dict)
    # Transaction counts per window: {"h1": {"buys": 120, "sells": 40}}
    txns: dict = field(default_factory=dict)
    liquidity_usd: float = 0.0
    fdv: float = 0.0
    market_cap: float = 0.0
    pair_created_at_ms: int = 0
    source: str = ""
    fetched_at: float = 0.0

    @property
    def key(self) -> str:
        return f"{self.chain}:{self.token_address}"

    def buy_pressure(self, window: str) -> Optional[float]:
        t = self.txns.get(window) or {}
        buys, sells = t.get("buys", 0), t.get("sells", 0)
        total = buys + sells
        return buys / total if total else None


@dataclass
class SecurityInfo:
    """On-chain / contract safety signals. Any field may be None if unknown."""

    is_honeypot: Optional[bool] = None
    buy_tax_pct: Optional[float] = None
    sell_tax_pct: Optional[float] = None
    lp_locked: Optional[bool] = None
    mintable: Optional[bool] = None
    holder_count: Optional[int] = None
    top10_holders_pct: Optional[float] = None
    source: str = ""

    @property
    def unknown(self) -> bool:
        return self.source == "" or all(
            getattr(self, f) is None
            for f in ("is_honeypot", "lp_locked", "top10_holders_pct", "mintable")
        )


@dataclass
class PumpSignal:
    """Output of the pump detector for a single pair."""

    is_pump: bool
    price_pct: float
    vol_spike: float
    buy_pressure: Optional[float]
    pair_age_hours: Optional[float]
    reasons: list = field(default_factory=list)


@dataclass
class Order:
    """A single suggested limit order."""

    side: str           # "buy" | "sell"
    label: str          # "entry" | "stop" | "tp1" ...
    price: float
    r_multiple: Optional[float] = None


@dataclass
class TradePlan:
    """Risk-sized set of suggested orders for one candidate."""

    entry: float
    stop: float
    take_profits: list           # list[Order]
    position_size: float         # units of the base token
    notional: float              # position_size * entry, in quote currency
    risk_amount: float           # worst-case loss in quote currency
    risk_pct: float              # worst-case loss as % of deposit
    capped_by_liquidity: bool = False
    side: str = "long"           # "long" or "short"
    grid_entries: list = field(default_factory=list)  # rung prices when grid sizing is on


@dataclass
class Candidate:
    """A fully-evaluated alert bundle ready to print."""

    pair: Pair
    pump: PumpSignal
    security: SecurityInfo
    score: float
    score_breakdown: dict
    plan: TradePlan
    # {"bybit": "https://...", ...} — populated when the coin is on a known CEX.
    cex_links: dict = field(default_factory=dict)
    # DexScreener URL for the on-chain pair (always available from DEX data).
    dex_url: str = ""
