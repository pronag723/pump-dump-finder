"""Common interface for on-chain security providers."""

from __future__ import annotations

from ..models import Pair, SecurityInfo


class SecurityProvider:
    name = "none"

    async def check(self, pair: Pair) -> SecurityInfo:
        """Return contract-safety signals for a pair. Default: unknown."""
        return SecurityInfo(source="")
