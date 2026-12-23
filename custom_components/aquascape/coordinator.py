"""DataUpdateCoordinator for Aquascape devices."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AquascapeAPIError, AquascapeAuthError, AquascapeClient, parse_v3
from .const import (
    CONF_SCAN_INTERVAL,
    CONF_DEVICE_TYPE,
    DEFAULT_SCAN_INTERVAL,
    DEVICE_TYPE_LIGHT,
    DEVICE_TYPE_PUMP,
    DOMAIN,
    PIN_ANIMATION_SPEED,
    PIN_BRIGHTNESS,
    PIN_POWER,
    PIN_PUMP_SPEED,
    PIN_RSSI,
    PIN_V3,
    PUMP_SPEED_MAX,
    PUMP_SPEED_MIN,
)

_LOGGER = logging.getLogger(__name__)


class AquascapeCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls the Aquascape REST endpoint and exposes parsed device state."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: AquascapeClient,
    ) -> None:
        scan_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}-{entry.entry_id}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.entry = entry
        self.client = client

    async def _async_update_data(self) -> dict[str, Any]:
        """Pull /getAll and shape it for the entities."""
        # Entries created before pump support are lighting hubs.
        device_type = self.entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_LIGHT)
        is_pump = device_type == DEVICE_TYPE_PUMP
        online = True
        try:
            if is_pump:
                # getAll does not say whether the pump is online and may return
                # its last known pins, so check the connection separately.
                raw, online = await asyncio.gather(
                    self.client.get_all(), self.client.is_connected()
                )
            else:
                raw = await self.client.get_all()
        except AquascapeAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except AquascapeAPIError as err:
            raise UpdateFailed(str(err)) from err

        if is_pump:
            try:
                power = int(float(raw[PIN_POWER.lower()])) == 1
            except (KeyError, TypeError, ValueError, OverflowError):
                # Guessing "off" could mislead automations.
                raise UpdateFailed("Pump reported no usable power state") from None
            speed: int | None
            try:
                speed = int(float(raw[PIN_PUMP_SPEED.lower()]))
                speed = max(PUMP_SPEED_MIN, min(PUMP_SPEED_MAX, speed))
            except (KeyError, TypeError, ValueError, OverflowError):
                speed = None
            return {
                "device_type": DEVICE_TYPE_PUMP,
                "online": online,
                "power": power,
                "pump_speed": speed,
            }

        # Pin keys come back lowercase from this backend ('v1', 'v2', ...)
        v3_str = raw.get(PIN_V3.lower(), "")
        v3 = parse_v3(v3_str) if v3_str else {
            "rgb": (0, 0, 0),
            "rgb_mode": False,
            "strobe": None,
            "palette": [],
        }

        return {
            "device_type": DEVICE_TYPE_LIGHT,
            "power": int(raw.get(PIN_POWER.lower(), 0)) == 1,
            "brightness": int(raw.get(PIN_BRIGHTNESS.lower(), 0)),
            "v3_raw": v3_str,
            "rgb": v3["rgb"],
            "rgb_mode": v3["rgb_mode"],
            "strobe": v3["strobe"],
            "palette": v3["palette"],
            "animation_speed": int(raw.get(PIN_ANIMATION_SPEED.lower(), 0)),
            "rssi": float(raw.get(PIN_RSSI.lower(), -100)),
        }

    async def async_request_refresh_soon(self, delay: float = 0.6) -> None:
        """Schedule a refresh shortly after a write so the UI catches up.

        We give the cloud a moment to reflect the write before polling.
        """
        from homeassistant.helpers.event import async_call_later

        async def _refresh(_now: Any) -> None:
            await self.async_request_refresh()

        async_call_later(self.hass, delay, _refresh)
