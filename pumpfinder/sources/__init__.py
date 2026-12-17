"""Price/volume data-source adapters."""

from .base import PriceSource
from .dexscreener import DexScreenerSource

__all__ = ["PriceSource", "DexScreenerSource", "build_sources"]


def build_sources(cfg, client):
    """Instantiate the enabled price sources from config."""
    sources = []
    if cfg.get("sources.dexscreener.enabled", False):
        sources.append(DexScreenerSource(cfg, client))
    # evm / solana / cex adapters are stubs — wire them here when implemented.
    return sources
