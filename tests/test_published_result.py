"""The published backtest number, pinned.

The README claims a specific result on the committed recording. A README claim
nobody can re-run is a claim; this test makes it a check. If a change to the
detector, the scorer or the sizing logic moves the number, CI says so — and the
README has to be updated deliberately rather than quietly going stale.
"""

from __future__ import annotations

import pytest

from pumpfinder.backtest.runner import SAMPLE, simulate, summarise
from pumpfinder.config import load_config
from pumpfinder.storage.state import SnapshotRecorder

# Exactly what README.md reports for `python -m pumpfinder backtest`.
PUBLISHED = {
    "signals": 46,
    "resolved": 43,
    "wins": 21,
    "open": 3,
    "cancelled": 0,
    "win_rate": 48.8,
    "total_r": 16.5,
    "pnl": 116.01,
}

pytestmark = pytest.mark.skipif(
    not SAMPLE.exists(), reason="sample recording not present"
)


@pytest.fixture(scope="module")
def result() -> dict:
    """Replay the committed sample with the shipped config."""
    rows = SnapshotRecorder.load(SAMPLE)
    return summarise(simulate(rows, load_config()))


def test_sample_recording_is_intact():
    rows = SnapshotRecorder.load(SAMPLE)
    assert len(rows) == 27_528
    assert len({r.key for r in rows}) == 94


@pytest.mark.parametrize("metric", ["signals", "resolved", "wins", "open", "cancelled"])
def test_trade_counts_match_the_readme(result, metric):
    assert result[metric] == PUBLISHED[metric]


@pytest.mark.parametrize("metric", ["win_rate", "total_r", "pnl"])
def test_performance_metrics_match_the_readme(result, metric):
    assert result[metric] == pytest.approx(PUBLISHED[metric], abs=0.05)


def test_the_edge_is_small_and_the_sample_is_small(result):
    """A guard against the README ever overselling this.

    43 resolved trades is not a validated strategy, and the win rate is below
    50% — the positive expectancy comes entirely from letting winners run
    further than losers. Both facts belong in the README, so assert them.
    """
    assert result["resolved"] < 100
    assert result["win_rate"] < 50.0
    assert result["total_r"] > 0
