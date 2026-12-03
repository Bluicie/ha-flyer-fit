"""Setup, reading and unloading (need pytest-homeassistant-custom-component)."""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from pytest_homeassistant_custom_component.common import (  # noqa: E402
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.flyer_fit.const import DOMAIN, POWER_ON_DELAY  # noqa: E402
from custom_components.flyer_fit.parser import FitData  # noqa: E402
from homeassistant.config_entries import ConfigEntryState  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers import device_registry as dr  # noqa: E402
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util  # noqa: E402

ADDRESS = "AA:BB:CC:DD:EE:FF"
SERIAL = "TESTSERIAL0001"
COORDINATOR = "custom_components.flyer_fit.coordinator"


@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations, enable_bluetooth):
    yield


def _reading() -> FitData:
    return FitData(
        serial=SERIAL,
        model="FIT E-Bike",
        battery=80,
        range_km=64,
        assist_modes=["OFF", "ECO", "STD", "AUTO", "HIGH"],
        assist_mode="ECO",
    )


async def _setup(hass: HomeAssistant, bike_on: bool, read_bike: AsyncMock) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS, title="Flyer test", data={})
    entry.add_to_hass(hass)
    with (
        patch(
            f"{COORDINATOR}.bluetooth.async_ble_device_from_address",
            return_value=MagicMock() if bike_on else None,
        ),
        patch(f"{COORDINATOR}.read_bike", read_bike),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def _state(hass: HomeAssistant, platform: str, key: str):
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{ADDRESS}_{key}")
    assert entity_id
    return hass.states.get(entity_id)


async def test_setup_reads_the_bike_and_stores_the_serial(hass):
    read_bike = AsyncMock(return_value=_reading())
    entry = await _setup(hass, bike_on=True, read_bike=read_bike)

    assert entry.state is ConfigEntryState.LOADED
    read_bike.assert_awaited_once()
    assert _state(hass, "sensor", "battery").state == "80"
    assert _state(hass, "sensor", "assist_mode").state == "eco"
    device = dr.async_get(hass).async_get_device(
        connections={(dr.CONNECTION_BLUETOOTH, ADDRESS)}
    )
    assert device is not None
    assert device.serial_number == SERIAL

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_bike_off_at_setup_is_not_read(hass):
    read_bike = AsyncMock(return_value=_reading())
    entry = await _setup(hass, bike_on=False, read_bike=read_bike)
    assert entry.state is ConfigEntryState.LOADED
    read_bike.assert_not_awaited()
    assert _state(hass, "sensor", "battery").state == "unknown"


async def test_switch_on_is_read_after_a_delay_and_only_once(hass):
    read_bike = AsyncMock(return_value=_reading())
    entry = await _setup(hass, bike_on=False, read_bike=read_bike)
    coordinator = entry.runtime_data

    with (
        patch(
            f"{COORDINATOR}.bluetooth.async_ble_device_from_address",
            return_value=MagicMock(),
        ),
        patch(f"{COORDINATOR}.read_bike", read_bike),
    ):
        # Switched on: not read right away.
        coordinator.async_handle_advertisement(MagicMock(), MagicMock())
        await hass.async_block_till_done()
        read_bike.assert_not_awaited()

        # More advertisements while it stays on do not trigger reads either.
        coordinator.async_handle_advertisement(MagicMock(), MagicMock())
        await hass.async_block_till_done()
        read_bike.assert_not_awaited()

        # After the delay it is read once. (The guard uses the real monotonic
        # clock, which async_fire_time_changed does not move.)
        coordinator._powered_on_at -= POWER_ON_DELAY
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=POWER_ON_DELAY + 1))
        await hass.async_block_till_done()
        read_bike.assert_awaited_once()

    assert _state(hass, "sensor", "battery").state == "80"


async def test_switched_off_before_the_delay_is_not_read(hass):
    read_bike = AsyncMock(return_value=_reading())
    entry = await _setup(hass, bike_on=False, read_bike=read_bike)
    coordinator = entry.runtime_data

    with patch(f"{COORDINATOR}.read_bike", read_bike):
        coordinator.async_handle_advertisement(MagicMock(), MagicMock())
        coordinator.async_handle_unavailable(MagicMock())
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=POWER_ON_DELAY + 1))
        await hass.async_block_till_done()
    read_bike.assert_not_awaited()
