"""On-chain / contract security providers (rug & honeypot signals)."""

from .base import SecurityProvider
from .goplus import GoPlusProvider

__all__ = ["SecurityProvider", "GoPlusProvider", "build_provider"]


def build_provider(cfg, client):
    if cfg.get("onchain.goplus.enabled", True):
        return GoPlusProvider(client)
    return SecurityProvider()
