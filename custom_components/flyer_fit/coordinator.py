"""Coordinator that reads the bike while it is switched on."""

from __future__ import annotations

from collections import deque
from datetime import datetime
import time
from typing import Any

from bleak.exc import BleakError

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .ble import read_bike
from .const import HISTORY_SIZE, LOGGER, POWER_ON_DELAY, UPDATE_INTERVAL
from .parser import FitData

type FlyerFitConfigEntry = ConfigEntry[FlyerFitCoordinator]


class FlyerFitCoordinator(DataUpdateCoordinator[FitData]):
    """Reads the bike when it is reachable and keeps the last values otherwise.

    The bike only advertises while its system is switched on. When it is off, the
    last read values are kept, so the battery level stays visible while parked.
    """

    config_entry: FlyerFitConfigEntry

    def __init__(self, hass: HomeAssistant, entry: FlyerFitConfigEntry, address: str) -> None:
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"Flyer FIT {address}",
            update_interval=UPDATE_INTERVAL,
            always_update=False,
        )
        self.address = address
        self.last_error: str | None = None
        self._device_info_read = False
        self._heard = False
        # Whether the bike was seen switched off since Home Assistant started; the first
        # advertisement after a restart is not a switch-on (setup already reads it).
        self._seen_off = False
        # When the bike was last switched on (monotonic), and the pending first read.
        self._powered_on_at = float("-inf")
        self._cancel_first_read: CALLBACK_TYPE | None = None
        entry.async_on_unload(self._cancel_pending_read)
        self.history: deque[dict[str, Any]] = deque(maxlen=HISTORY_SIZE)

    def _remember(self, data: FitData) -> None:
        """Keep readings whose raw values changed, for decoding more fields.

        Shown in the diagnostics download. Device info is left out (it never
        changes), live notifications are kept when there are any.
        """
        raw = {k: v for k, v in data.raw.items() if "abab" in k}
        last = self.history[-1]["raw"] if self.history else None
        if raw == last and not data.notifications:
            return
        self.history.append(
            {
                "time": dt_util.now().isoformat(timespec="seconds"),
                "raw": raw,
                "notifications": data.notifications,
            }
        )

    @property
    def powered_on(self) -> bool:
        """Whether the bike is advertising, i.e. switched on."""
        return bluetooth.async_address_present(self.hass, self.address, connectable=True)

    @callback
    def async_handle_advertisement(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        """The bike was heard. When it was just switched on, read it a bit later.

        Only the switch-on counts: other advertisements leave the reading to the
        regular update interval.
        """
        if self._heard:
            return
        # Switched on: update the "powered on" sensor once, not per advertisement.
        self._heard = True
        self.async_update_listeners()
        if not self._seen_off:
            return
        self._powered_on_at = time.monotonic()
        self._cancel_pending_read()
        self._cancel_first_read = async_call_later(
            self.hass, POWER_ON_DELAY, self._async_first_read
        )

    @callback
    def _async_first_read(self, _now: datetime) -> None:
        self._cancel_first_read = None
        self.config_entry.async_create_background_task(
            self.hass, self.async_request_refresh(), "flyer_fit_refresh"
        )

    @callback
    def _cancel_pending_read(self) -> None:
        if self._cancel_first_read is not None:
            self._cancel_first_read()
            self._cancel_first_read = None

    @callback
    def async_handle_unavailable(self, service_info: bluetooth.BluetoothServiceInfoBleak) -> None:
        """The bike stopped advertising (switched off)."""
        self._heard = False
        self._seen_off = True
        self._cancel_pending_read()
        self.async_update_listeners()

    async def _async_update_data(self) -> FitData:
        previous = self.data or FitData()
        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if ble_device is None:
            self._seen_off = True
            return previous
        if time.monotonic() - self._powered_on_at < POWER_ON_DELAY - 1:
            # Just switched on; the first read is scheduled once it has started up.
            return previous

        try:
            data = await read_bike(ble_device, read_device_info=not self._device_info_read)
        except (BleakError, TimeoutError) as err:
            self.last_error = str(err)
            LOGGER.debug("Reading %s failed, keeping last values: %s", self.address, err)
            return previous

        self.last_error = None
        self._remember(data)
        if data.serial or data.model:
            self._device_info_read = True
        # Keep device info and fields the bike did not report this time.
        for field in ("manufacturer", "model", "serial", "battery", "range_km",
                      "voltage", "current", "power", "odometer_km", "riding_time_h",
                      "assist_mode"):
            if getattr(data, field) is None:
                setattr(data, field, getattr(previous, field))
        if not data.assist_modes:
            data.assist_modes = previous.assist_modes
        self._update_device_info(data, previous)
        return data

    def _update_device_info(self, data: FitData, previous: FitData) -> None:
        """Store the serial number on the device once it has been read.

        The entities create the device before the first read, so without this the
        device page would never show the serial number.
        """
        if not data.serial or data.serial == previous.serial:
            return
        dev_reg = dr.async_get(self.hass)
        connection = (dr.CONNECTION_BLUETOOTH, self.address)
        if hasattr(dev_reg, "async_get_device_by_connection"):  # Home Assistant 2026.11+
            device = dev_reg.async_get_device_by_connection(
                connection, self.config_entry.entry_id
            )
        else:
            device = dev_reg.async_get_device(connections={connection})
        if device is not None and device.serial_number != data.serial:
            dev_reg.async_update_device(device.id, serial_number=data.serial)
