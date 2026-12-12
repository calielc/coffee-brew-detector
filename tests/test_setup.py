"""async_setup registers every action with Home Assistant's real call signature."""

from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path
import re
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

pytest.importorskip("homeassistant")

from homeassistant.core import ServiceRegistry

from custom_components.coffee_brew_detector import async_setup
from custom_components.coffee_brew_detector.const import DOMAIN

SERVICES_YAML = Path(__file__).parent.parent / "custom_components" / "coffee_brew_detector" / "services.yaml"


async def test_every_action_in_services_yaml_is_registered():
    hass = MagicMock()
    hass.services = create_autospec(ServiceRegistry, instance=True)  # wrong arguments raise TypeError
    assert await async_setup(hass, {}) is True
    registered = {c.args[1] for c in hass.services.async_register.call_args_list if c.args[0] == DOMAIN}
    documented = set(re.findall(r"(?m)^([a-z_]+):", SERVICES_YAML.read_text(encoding="utf-8")))
    assert registered == documented


# ---- the import and export actions ------------------------------------------------------------------


def _handlers(tmp_path, engine):
    from types import SimpleNamespace

    hass = MagicMock()
    hass.services = create_autospec(ServiceRegistry, instance=True)
    hass.config.path = lambda p: str(tmp_path / p)
    hass.config.is_allowed_path = lambda p: (
        Path(p).resolve().is_relative_to(tmp_path.resolve())
    )  # like HA: .. is resolved

    async def run(target, *args):
        return target(*args)

    hass.async_add_executor_job = run
    hass.config_entries.async_loaded_entries.return_value = [SimpleNamespace(entry_id="e", runtime_data=engine)]
    return hass


async def _register(hass):
    await async_setup(hass, {})
    return {c.args[1]: (c.args[2], c.kwargs["schema"]) for c in hass.services.async_register.call_args_list}


def _call(registered, name, **data):
    handler, schema = registered[name]
    return handler(MagicMock(data=schema(data)))


async def test_export_to_file_writes_the_profile_and_still_returns_it(tmp_path):
    engine = MagicMock()
    engine.export_profile.return_value = {"format": "coffee_brew_detector.profile", "name": "Cup"}
    registered = await _register(_handlers(tmp_path, engine))
    result = await _call(registered, "export_to_file", profile="Cup", file="coffee/cup.json")
    assert result["name"] == "Cup"
    assert json.loads((tmp_path / "coffee" / "cup.json").read_text(encoding="utf-8"))["name"] == "Cup"
    assert await _call(registered, "export_to_file", profile="Cup") == result  # no file: only returned


async def test_import_from_file_reads_json_and_passes_the_profile_fields(tmp_path):
    (tmp_path / "cup.json").write_text('{"curve": [[0, 900], [5, 900]]}')
    engine = MagicMock()
    engine.import_profile.return_value = {"profile": "Cup", "created": True, "examples": 1}
    registered = await _register(_handlers(tmp_path, engine))
    await _call(registered, "import_from_file", file="cup.json", profile="Cup", brewing=True, counters={"Cup": 1})
    args, kwargs = engine.import_profile.call_args
    assert args == ({"curve": [[0, 900], [5, 900]]}, "Cup", False)
    assert kwargs == {"brewing": True, "counters": {"Cup": 1}, "min_power_w": None, "settle_s": None}


@pytest.mark.parametrize(
    ("file", "text", "error"),
    [
        ("../elsewhere.json", "{}", "not an allowed path"),
        ("bad.json", "not json", "Cannot read"),
        ("none.json", None, "Cannot read"),
    ],
)
async def test_import_from_file_refuses_bad_paths_and_files(tmp_path, file, text, error):
    from homeassistant.exceptions import ServiceValidationError

    folder = tmp_path / "config"
    folder.mkdir()
    if text is not None:
        (folder / file.removeprefix("../")).write_text(text)
    registered = await _register(_handlers(folder, MagicMock()))
    with pytest.raises(ServiceValidationError, match=error):
        await _call(registered, "import_from_file", file=file)


async def test_an_import_error_becomes_a_validation_error(tmp_path):
    from homeassistant.exceptions import ServiceValidationError

    engine = MagicMock()
    engine.import_profile.side_effect = ValueError("A new profile needs brewing")
    registered = await _register(_handlers(tmp_path, engine))
    with pytest.raises(ServiceValidationError, match="needs brewing"):
        await _call(registered, "import_from_data", profile_data={"watts": [1]}, profile="Cup")


async def test_the_old_names_still_work_and_say_they_are_deprecated(tmp_path, caplog):
    engine = MagicMock()
    engine.export_profile.return_value = {"name": "Cup"}
    engine.import_profile.return_value = {"profile": "Cup"}
    registered = await _register(_handlers(tmp_path, engine))
    assert await _call(registered, "export_profile", profile="Cup") == {"name": "Cup"}
    assert await _call(registered, "import_profile", profile_data={"x": 1}) == {"profile": "Cup"}
    assert "export_profile is deprecated" in caplog.text and "use coffee_brew_detector.import_from_data" in caplog.text


async def test_import_from_history_converts_the_range_to_utc_and_passes_it_on(tmp_path):
    engine = MagicMock()
    engine.async_import_from_history = AsyncMock(return_value={"added": False})
    registered = await _register(_handlers(tmp_path, engine))
    await _call(
        registered, "import_from_history", profile="Cup", start="2026-12-08 09:05:30", end="2026-12-08 09:07:10"
    )
    args, kwargs = engine.async_import_from_history.call_args
    assert args[0] == "Cup" and args[1].utcoffset() == timedelta(0) and args[2] - args[1] == timedelta(seconds=100)
    assert kwargs["preview"] is True and kwargs["add_counts"] is False
