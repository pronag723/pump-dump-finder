"""Cooldown/dedupe tracking and raw snapshot recording for backtests."""

from __future__ import annotations

import gzip
import json
import time
from dataclasses import asdict
from pathlib import Path

from ..config import ROOT
from ..models import Pair

DATA = ROOT / "data"


class Cooldown:
    """Suppresses repeat alerts for the same coin within a time window."""

    def __init__(self, seconds: int):
        self.seconds = seconds
        self._last: dict[str, float] = {}

    def ready(self, key: str) -> bool:
        last = self._last.get(key, 0.0)
        return (time.time() - last) >= self.seconds

    def mark(self, key: str) -> None:
        self._last[key] = time.time()


class SnapshotRecorder:
    """Appends every fetched pair snapshot to data/snapshots.jsonl for replay."""

    def __init__(self, enabled: bool):
        self.enabled = enabled
        self.path = DATA / "snapshots.jsonl"
        if enabled:
            DATA.mkdir(exist_ok=True)

    def record(self, pairs: list[Pair]) -> None:
        if not self.enabled or not pairs:
            return
        with open(self.path, "a", encoding="utf-8") as f:
            for p in pairs:
                f.write(json.dumps(asdict(p)) + "\n")

    @staticmethod
    def load(path: str | Path) -> list[Pair]:
        """Read a snapshot recording. Transparently handles ``.gz``.

        The committed sample is gzipped (19 MB of JSON compresses to ~3 MB), so
        cloning the repository doesn't cost more than the code is worth.
        """
        path = Path(path)
        opener = gzip.open if path.suffix == ".gz" else open
        rows: list[Pair] = []
        with opener(path, "rt", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    rows.append(Pair(**json.loads(line)))
        return rows
