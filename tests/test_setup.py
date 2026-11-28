"""async_setup registers every action with Home Assistant's real call signature."""

from __future__ import annotations

from pathlib import Path
import re
from unittest.mock import MagicMock, create_autospec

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
    documented = set(re.findall(r"(?m)^([a-z_]+):", SERVICES_YAML.read_text()))
    assert registered == documented
