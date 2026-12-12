"""Reading watts: straight from a Shelly plug, or from the power entity when the plug does not answer."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

pytest.importorskip("homeassistant")

from custom_components.coffee_brew_detector.engine import CoffeeEngine, read_plug

ENGINE = "custom_components.coffee_brew_detector.engine"


class _Response:
    def __init__(self, status: int = 200, body: dict | None = None):
        self.status, self._body = status, body

    async def json(self, content_type=None):
        if self._body is None:
            raise ValueError("no JSON")
        return self._body

    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientResponseError(MagicMock(), (), status=self.status)


def _session(*responses):
    """A session whose successive get() calls give these responses (an exception is raised instead)."""
    queue = list(responses)
    session = MagicMock()

    @asynccontextmanager
    async def get(url, timeout=None):
        item = queue.pop(0)
        session.urls.append(url)
        if isinstance(item, Exception):
            raise item
        yield item

    session.urls = []
    session.get = get
    return session


async def test_a_gen1_plug_answers_on_the_meter_address():
    session = _session(_Response(200, {"power": 812.5}))
    assert await read_plug(session, "10.0.0.9") == 812.5
    assert session.urls == ["http://10.0.0.9/meter/0"]


@pytest.mark.parametrize(
    "first",
    [
        _Response(404),
        aiohttp.ClientError(),
        TimeoutError(),
        _Response(200, {"other": 1}),
        _Response(200, None),
        _Response(200, {"power": None}),
        _Response(200, {"power": float("nan")}),
    ],
)
async def test_a_gen2_plug_is_asked_when_the_meter_address_gives_nothing(first):
    session = _session(first, _Response(200, {"apower": 7.25}))
    assert await read_plug(session, "10.0.0.9") == 7.25
    assert session.urls[-1] == "http://10.0.0.9/rpc/Switch.GetStatus?id=0"


async def test_a_plug_that_answers_neither_way_raises():
    session = _session(_Response(404), _Response(500))
    with pytest.raises(aiohttp.ClientResponseError):
        await read_plug(session, "10.0.0.9")


@pytest.fixture
def engine() -> CoffeeEngine:
    entry = MagicMock()
    entry.data = {"power_entity": "sensor.coffee_power", "plug_host": "10.0.0.9"}
    entry.options = {}
    entry.entry_id = "entry1"
    e = CoffeeEngine(MagicMock(), entry)
    e._save = lambda: None
    e.sample = MagicMock()
    e._schedule_phase_model = MagicMock()  # its background task is not under test here
    return e


async def test_a_poll_hands_the_reading_to_the_detector(engine):
    with patch(f"{ENGINE}.read_plug", AsyncMock(return_value=640.0)), patch(f"{ENGINE}.async_get_clientsession"):
        await engine._async_poll(datetime.now(UTC))
    assert engine.sample.call_args.args[1] == 640.0 and not engine._busy


async def test_a_poll_is_skipped_while_the_last_one_runs(engine):
    engine._busy = True
    with patch(f"{ENGINE}.read_plug", AsyncMock()) as reader:
        await engine._async_poll(datetime.now(UTC))
    reader.assert_not_awaited()


async def test_after_ten_failed_polls_the_power_entity_takes_over_and_the_plug_comes_back(engine, caplog):
    caplog.set_level("INFO")
    engine.source = "plug"
    failing = AsyncMock(side_effect=TimeoutError())
    with patch(f"{ENGINE}.read_plug", failing), patch(f"{ENGINE}.async_get_clientsession"):
        for _ in range(9):
            await engine._async_poll(datetime.now(UTC))
        assert engine.source == "plug"
        await engine._async_poll(datetime.now(UTC))
    assert engine.source == "entity" and "not answering" in caplog.text and not engine._busy
    with patch(f"{ENGINE}.read_plug", AsyncMock(return_value=5.0)), patch(f"{ENGINE}.async_get_clientsession"):
        await engine._async_poll(datetime.now(UTC))
    assert engine.source == "plug" and "answering again" in caplog.text and engine._poll_failures == 0


def _changed(state):
    return MagicMock(data={"new_state": state})


def test_the_power_entity_is_read_only_when_the_plug_is_not(engine):
    state = MagicMock(state="812.5", last_updated=datetime(2026, 12, 12, 9, 0, tzinfo=UTC))
    engine.source = "plug"
    engine._async_entity_changed(_changed(state))
    engine.sample.assert_not_called()
    engine.source = "entity"
    engine._async_entity_changed(_changed(state))
    engine.sample.assert_called_once_with(state.last_updated.timestamp(), 812.5)


@pytest.mark.parametrize("state", [None, MagicMock(state="unavailable"), MagicMock(state="unknown")])
def test_a_missing_or_non_numeric_power_state_is_ignored(engine, state):
    engine.source = "entity"
    engine._async_entity_changed(_changed(state))
    engine.sample.assert_not_called()


async def test_start_polls_the_plug_and_listens_to_the_power_entity(engine):
    engine._store.async_load = AsyncMock(return_value=None)
    with (
        patch(f"{ENGINE}.async_track_time_interval") as interval,
        patch(f"{ENGINE}.async_track_state_change_event") as changes,
    ):
        await engine.async_start()
    assert engine.source == "plug"
    assert [c.args[1] for c in interval.call_args_list] == [engine._async_poll, engine._async_tick]
    changes.assert_called_once()
    assert engine.entry.async_on_unload.call_count == 3


async def test_start_without_a_plug_only_listens_to_the_entity(engine):
    engine.plug_host = None
    engine._store.async_load = AsyncMock(return_value=None)
    with patch(f"{ENGINE}.async_track_time_interval") as interval, patch(f"{ENGINE}.async_track_state_change_event"):
        await engine.async_start()
    assert engine.source == "entity" and [c.args[1] for c in interval.call_args_list] == [engine._async_tick]


def test_a_tick_while_paused_does_nothing(engine):
    engine.set_detecting(False)
    engine.detector = MagicMock()
    engine._async_tick(datetime.now(UTC))
    engine.detector.flush.assert_not_called()


def test_a_tick_closes_a_finished_wave_or_checks_the_wave_in_progress(engine):
    engine.detector = MagicMock()
    engine._wave_done = MagicMock()
    engine._recognise_early = MagicMock()
    engine.detector.flush.return_value = "wave"
    engine._async_tick(datetime.now(UTC))
    engine._wave_done.assert_called_once_with("wave")
    engine.detector.flush.return_value = None
    engine._async_tick(datetime.now(UTC))
    engine._recognise_early.assert_called_once()


def test_a_tick_tells_the_entities_when_a_due_day_arrives(engine):
    engine.detector = MagicMock(flush=MagicMock(return_value=None))
    engine._recognise_early = MagicMock()
    listener = MagicMock()
    engine.add_listener(listener)
    engine._overdue = {"nothing": True}  # differs from today's answer
    engine._async_tick(datetime.now(UTC))
    listener.assert_called_once()


async def test_stop_saves_the_data(engine):
    engine._store.async_save = AsyncMock()
    await engine.async_stop()
    engine._store.async_save.assert_awaited_once()


def test_listeners_can_be_removed(engine):
    cb = MagicMock()
    for add in (engine.add_listener, engine.add_profile_listener, engine.add_profile_removed_listener):
        remove = add(cb)
        remove()
    engine._notify()
    cb.assert_not_called()


@pytest.mark.parametrize("body", [{"apower": None}, {"apower": float("inf")}, {"apower": "text"}])
async def test_a_reading_that_is_not_a_number_is_an_error_not_a_value(body):
    session = _session(_Response(404), _Response(200, body))
    with pytest.raises((TypeError, ValueError)):
        await read_plug(session, "10.0.0.9")


async def test_a_poll_with_a_null_power_counts_as_a_failure(engine):
    with (
        patch(f"{ENGINE}.read_plug", AsyncMock(side_effect=TypeError("null"))),
        patch(f"{ENGINE}.async_get_clientsession"),
    ):
        await engine._async_poll(datetime.now(UTC))
    assert engine._poll_failures == 1 and not engine._busy
