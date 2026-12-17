"""Common interface every price source implements."""

from __future__ import annotations

from typing import List

from ..models import Pair


class PriceSource:
    name = "base"

    async def discover(self) -> List[str]:
        """Return candidate identifiers ("chain:address") to evaluate this cycle."""
        raise NotImplementedError

    async def fetch_pairs(self, ids: List[str]) -> List[Pair]:
        """Resolve identifiers into normalised Pair snapshots."""
        raise NotImplementedError
