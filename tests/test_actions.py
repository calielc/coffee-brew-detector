"""The actions that change a profile, the detection and the maintenance dates; entry setup and unload."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest

pytest.importorskip("homeassistant")

from homeassistant.core import ServiceRegistry
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from custom_components.coffee_brew_detector import (
    PLATFORMS,
    RECORD_PROFILE_SCHEMA,
    _async_reload,
    async_setup,
    async_setup_entry,
    async_unload_entry,
)


def _hass(*engines):
    hass = MagicMock()
    hass.services = create_autospec(ServiceRegistry, instance=True)
    hass.config_entries.async_loaded_entries.return_value = [
        SimpleNamespace(entry_id=f"e{i}", runtime_data=engine) for i, engine in enumerate(engines)
    ]
    return hass


async def _register(hass):
    await async_setup(hass, {})
    return {c.args[1]: (c.args[2], c.kwargs["schema"]) for c in hass.services.async_register.call_args_list}


def _call(registered, name, **data):
    handler, schema = registered[name]
    return handler(MagicMock(data=schema(data)))


async def test_record_profile_starts_a_recording_with_the_old_field_names():
    engine = MagicMock(detecting=True)
    registered = await _register(_hass(engine))
    await _call(registered, "record_profile", profile="Cup", drink=True, counter="Coffee", count=2)
    args, kwargs = engine.record_profile.call_args
    assert args == ("Cup", True)
    assert kwargs["counters"] == {"Coffee": 2} and kwargs["timeout_s"] == 60.0


def test_the_old_counter_field_alone_counts_once_for_the_profile():
    data = RECORD_PROFILE_SCHEMA({"profile": "Cup", "brewing": False, "counter": "Cup"})
    assert data["counters"] == {"Cup": 1}


async def test_record_profile_refuses_while_detection_is_paused():
    engine = MagicMock(detecting=False)
    registered = await _register(_hass(engine))
    with pytest.raises(ServiceValidationError, match="paused"):
        await _call(registered, "record_profile", profile="Cup", brewing=True)
    engine.record_profile.assert_not_called()


async def test_an_action_needs_exactly_one_coffee_maker():
    registered = await _register(_hass(MagicMock(), MagicMock()))
    with pytest.raises(ServiceValidationError, match="config_entry_id"):
        await _call(registered, "start_detection")
    registered = await _register(_hass())
    with pytest.raises(ServiceValidationError, match="config_entry_id"):
        await _call(registered, "start_detection")


async def test_config_entry_id_picks_one_of_several_coffee_makers():
    first, second = MagicMock(), MagicMock()
    registered = await _register(_hass(first, second))
    await _call(registered, "stop_detection", config_entry_id="e1")
    second.set_detecting.assert_called_once_with(False)
    first.set_detecting.assert_not_called()


async def test_detection_can_be_started_again():
    engine = MagicMock()
    registered = await _register(_hass(engine))
    await _call(registered, "start_detection")
    engine.set_detecting.assert_called_once_with(True)


@pytest.mark.parametrize(
    ("action", "method", "data"),
    [
        ("update_profile", "update_profile", {"profile": "Cup", "brewing": True}),
        ("set_count", "set_count", {"profile": "Cup", "count": 3}),
        ("export_to_file", "export_profile", {"profile": "Cup"}),
    ],
)
async def test_an_unknown_profile_is_refused(action, method, data):
    engine = MagicMock()
    getattr(engine, method).return_value = None
    registered = await _register(_hass(engine))
    with pytest.raises(ServiceValidationError, match="No profile named Cup"):
        await _call(registered, action, **data)


async def test_update_profile_and_set_count_return_what_the_engine_answers():
    engine = MagicMock()
    engine.update_profile.return_value = {"profile": "Cup"}
    engine.set_count.return_value = {"counts": {"Cup": 3}}
    registered = await _register(_hass(engine))
    assert await _call(registered, "update_profile", profile="Cup", min_power=5, settle_time=4) == {"profile": "Cup"}
    assert engine.update_profile.call_args.kwargs["min_power_w"] == 5.0
    assert await _call(registered, "set_count", profile="Cup", count=3) == {"counts": {"Cup": 3}}


async def test_delete_profile_refuses_an_unknown_profile():
    engine = MagicMock()
    engine.delete_profile.return_value = False
    registered = await _register(_hass(engine))
    with pytest.raises(ServiceValidationError, match="No profile named Cup"):
        await _call(registered, "delete_profile", profile="Cup")
    engine.delete_profile.return_value = True
    await _call(registered, "delete_profile", profile="Cup", keep_counter=True)
    assert engine.delete_profile.call_args.args == ("Cup", True)


async def test_cancel_record_profile_needs_a_recording():
    engine = MagicMock()
    engine.cancel_record_profile.return_value = False
    registered = await _register(_hass(engine))
    with pytest.raises(ServiceValidationError, match="No profile recording"):
        await _call(registered, "cancel_record_profile")
    engine.cancel_record_profile.return_value = True
    await _call(registered, "cancel_record_profile")


async def test_mark_done_refuses_a_date_in_the_future_and_accepts_today():
    engine = MagicMock()
    engine.mark_done.return_value = {"task": "filter"}
    registered = await _register(_hass(engine))
    tomorrow = dt_util.now().date() + timedelta(days=1)
    with pytest.raises(ServiceValidationError, match="future"):
        await _call(registered, "mark_done", task="filter", date=tomorrow.isoformat())
    today = dt_util.now().date()
    assert await _call(registered, "mark_done", task="filter", date=today.isoformat()) == {"task": "filter"}
    assert engine.mark_done.call_args.args == ("filter", today)
    await _call(registered, "mark_done", task="filter")
    assert engine.mark_done.call_args.args == ("filter", None)


async def test_export_to_file_reports_a_folder_that_cannot_be_written(tmp_path):
    engine = MagicMock()
    engine.export_profile.return_value = {"name": "Cup"}
    hass = _hass(engine)
    hass.config.path = lambda p: str(tmp_path / p)
    hass.config.is_allowed_path = lambda p: True

    async def run(target, *args):
        return target(*args)

    hass.async_add_executor_job = run
    (tmp_path / "blocked").write_text("a file where a folder should be")
    registered = await _register(hass)
    with pytest.raises(ServiceValidationError, match="Cannot write"):
        await _call(registered, "export_to_file", profile="Cup", file="blocked/cup.json")


async def test_import_from_history_turns_a_value_error_into_a_validation_error():
    engine = MagicMock()
    engine.async_import_from_history = AsyncMock(side_effect=ValueError("No wave in that range"))
    registered = await _register(_hass(engine))
    with pytest.raises(ServiceValidationError, match="No wave"):
        await _call(
            registered, "import_from_history", profile="Cup", start="2026-12-08 09:05:30", end="2026-12-08 09:07:10"
        )


async def test_setup_starts_the_engine_forwards_the_platforms_and_reloads_on_change():
    hass = MagicMock()
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    hass.config_entries.async_reload = AsyncMock()
    entry = MagicMock(entry_id="entry1")
    engine = MagicMock()
    engine.async_start = AsyncMock()
    with patch("custom_components.coffee_brew_detector.CoffeeEngine", return_value=engine):
        assert await async_setup_entry(hass, entry) is True
    engine.async_start.assert_awaited_once()
    assert entry.runtime_data is engine
    hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(entry, PLATFORMS)
    entry.add_update_listener.assert_called_once_with(_async_reload)
    await _async_reload(hass, entry)
    hass.config_entries.async_reload.assert_awaited_once_with("entry1")


@pytest.mark.parametrize("unloaded", [True, False])
async def test_unload_saves_the_engine_only_when_the_platforms_unloaded(unloaded):
    hass = MagicMock()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=unloaded)
    engine = MagicMock()
    engine.async_stop = AsyncMock()
    entry = MagicMock(runtime_data=engine)
    assert await async_unload_entry(hass, entry) is unloaded
    assert engine.async_stop.await_count == int(unloaded)


@pytest.mark.parametrize("file", ["configuration.yaml", "secrets.yaml", "cup", ".storage/auth", ".storage/cup.json"])
async def test_export_and_import_refuse_files_that_are_not_a_json_export(tmp_path, file):
    engine = MagicMock()
    engine.export_profile.return_value = {"name": "Cup"}
    hass = _hass(engine)
    hass.config.path = lambda p: str(tmp_path / p)
    hass.config.is_allowed_path = lambda p: True
    (tmp_path / "configuration.yaml").write_text("keep me")
    registered = await _register(hass)
    for action, data in (("export_to_file", {"profile": "Cup"}), ("import_from_file", {})):
        with pytest.raises(ServiceValidationError, match=r"not a \.json file|in \.storage"):
            await _call(registered, action, file=file, **data)
    assert (tmp_path / "configuration.yaml").read_text() == "keep me"
    engine.import_profile.assert_not_called()
