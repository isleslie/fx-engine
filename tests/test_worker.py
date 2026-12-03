"""Worker tests: run_ingest end to end with canned observations (no network)."""

from __future__ import annotations

import pytest

from fxengine import worker
from fxengine.config import settings
from fxengine.models import Observation, Side, Tier, utcnow
from fxengine.storage import Storage


@pytest.fixture()
def ingest(tmp_path, monkeypatch):
    now = utcnow()
    observations = [
        Observation("aboki", Tier.AGGREGATOR, "USD", Side.MID, 1460.0, now),
        Observation("ngnrates", Tier.AGGREGATOR, "USD", Side.MID, 1462.0, now),
        Observation("quidax", Tier.P2P, "USD", Side.MID, 1300.0, now),
        Observation("cbn", Tier.OFFICIAL, "USD", Side.MID, 1384.0, now),
    ]

    async def canned():
        return observations

    monkeypatch.setattr(worker, "gather_observations", canned)
    storage = Storage(tmp_path / "worker.db")
    yield lambda: (worker.run_ingest(storage), storage)[1]
    storage.close()


def test_inactive_p2p_is_stored_but_does_not_move_the_rate(ingest):
    storage = ingest()
    assert 1460 <= storage.latest_consensus("USD")["rate"] <= 1462
    assert [t["tier"] for t in storage.latest_tier_consensus("USD")] == ["tier1_aggregator"]
    assert "quidax" in {r["source"] for r in storage.latest_observations("USD")}
    assert "quidax" not in storage.reliability_scores("USD")


def test_active_p2p_is_blended_again(ingest, monkeypatch):
    monkeypatch.setattr(settings, "active_tiers", ["tier1_aggregator", "tier2_p2p"])
    storage = ingest()
    assert storage.latest_consensus("USD")["rate"] < 1400
