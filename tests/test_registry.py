"""Config-driven Tier-1 registry tests. Offline: respx + saved fixtures.

The parametrized test loops every ENABLED registry entry against
tests/fixtures/<name>.html, so adding a registry source automatically requires
a fixture and gets a smoke test for free.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx

from fxengine.adapters import generic, live_adapters
from fxengine.adapters.base import make_client
from fxengine.adapters.generic import (
    GenericSurveyAdapter,
    check_not_frozen,
    load_registry,
    parse_entry,
)
from fxengine.models import Side, Tier

FIX = Path(__file__).parent / "fixtures"
MAJORS = ["USD", "GBP", "EUR"]
ENABLED = load_registry()


def _by_name(name: str):
    return next(e for e in ENABLED if e.name == name)


def _rows(name: str) -> dict[tuple[str, Side], float]:
    entry = _by_name(name)
    html = (FIX / f"{name}.html").read_text(encoding="utf-8")
    return {(c, side): rate for c, side, rate in parse_entry(entry, html, MAJORS)}


@pytest.mark.parametrize("entry", ENABLED, ids=lambda e: e.name)
def test_enabled_entry_extracts_all_majors(entry):
    # Requires tests/fixtures/<name>.html — a new registry source needs a fixture.
    html = (FIX / f"{entry.name}.html").read_text(encoding="utf-8")
    codes = {c for c, _, _ in parse_entry(entry, html, MAJORS)}
    assert set(MAJORS) <= codes


def test_ngnrates_values_match_legacy_parser():
    r = _rows("ngnrates")
    assert (r[("USD", Side.BUY)], r[("USD", Side.SELL)]) == (1390.0, 1400.0)
    assert (r[("EUR", Side.BUY)], r[("EUR", Side.SELL)]) == (1595.0, 1640.0)
    assert (r[("GBP", Side.BUY)], r[("GBP", Side.SELL)]) == (1850.0, 1880.0)


# The fixture's latest session: 03 Dec 2026, 03:54 PM Lagos = 14:54 UTC.
NBM_PUBLISHED = datetime(2026, 12, 3, 14, 54, tzinfo=UTC)
NBM_HTML = (FIX / "nairablackmarket.html").read_text(encoding="utf-8")


def test_nairablackmarket_reads_only_the_latest_session():
    rows = parse_entry(_by_name("nairablackmarket"), NBM_HTML, MAJORS)
    assert len(rows) == 6  # three sessions on the page; one buy + sell per major
    r = {(c, side): rate for c, side, rate in rows}
    assert (r[("USD", Side.BUY)], r[("USD", Side.SELL)]) == (1450.0, 1465.0)
    assert (r[("GBP", Side.BUY)], r[("GBP", Side.SELL)]) == (1870.0, 1909.0)
    assert (r[("EUR", Side.BUY)], r[("EUR", Side.SELL)]) == (1570.0, 1610.0)


def test_frozen_guard_accepts_fresh_and_rejects_old_page():
    entry = _by_name("nairablackmarket")
    check_not_frozen(entry, NBM_HTML, NBM_PUBLISHED + timedelta(hours=119))
    with pytest.raises(ValueError, match="stale"):
        check_not_frozen(entry, NBM_HTML, NBM_PUBLISHED + timedelta(hours=121))


def test_frozen_guard_fails_closed_when_publish_time_missing():
    with pytest.raises(ValueError, match="publish time not found"):
        check_not_frozen(_by_name("nairablackmarket"), "<html></html>", NBM_PUBLISHED)


@respx.mock
def test_adapter_drops_a_frozen_page(monkeypatch):
    entry = _by_name("nairablackmarket")
    respx.get(entry.url).mock(return_value=httpx.Response(200, text=NBM_HTML))

    async def run():
        async with make_client() as client:
            return await GenericSurveyAdapter(client, entry).fetch()

    monkeypatch.setattr(generic, "utcnow", lambda: NBM_PUBLISHED + timedelta(hours=1))
    assert {o.currency for o in asyncio.run(run())} == {"USD", "GBP", "EUR"}
    monkeypatch.setattr(generic, "utcnow", lambda: NBM_PUBLISHED + timedelta(days=30))
    with pytest.raises(ValueError, match="stale"):
        asyncio.run(run())


def test_live_panel_has_no_dead_or_frozen_sources():
    names = {a.name for a in live_adapters(client=None)}
    assert names == {"cbn", "aboki", "quidax", "luno", "ngnrates", "nairablackmarket"}


def test_disabled_entries_excluded():
    names = {e.name for e in ENABLED}
    assert not {"fxratetoday", "nairatoday"} & names  # enabled: false in the registry
    assert {"ngnrates", "nairablackmarket"} <= names


def test_missing_registry_degrades_to_empty(tmp_path):
    assert load_registry(tmp_path / "nope.yaml") == []


@respx.mock
def test_generic_adapter_fetch_emits_filtered_majors():
    entry = _by_name("ngnrates")
    html = (FIX / "ngnrates.html").read_text(encoding="utf-8")
    respx.get(entry.url).mock(return_value=httpx.Response(200, text=html))

    async def run():
        async with make_client() as client:
            return await GenericSurveyAdapter(client, entry).fetch()

    obs = asyncio.run(run())
    assert {o.currency for o in obs} == {"USD", "GBP", "EUR"}  # minors filtered out
    usd = {o.side: o.rate for o in obs if o.currency == "USD"}
    assert usd[Side.BUY] == 1390.0 and usd[Side.SELL] == 1400.0
    assert all(o.tier is Tier.AGGREGATOR and o.source == "ngnrates" for o in obs)
