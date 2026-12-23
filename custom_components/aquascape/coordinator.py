"""DataUpdateCoordinator for Aquascape devices."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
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

# How long to trust a successful pump command over a poll that disagrees. Keep it
# short: automations check the fan after a command to decide whether to retry.
COMMAND_HOLD_SECONDS = 5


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
        self._commanded: dict[str, tuple[Any, float]] = {}

    async def _async_update_data(self) -> dict[str, Any]:
        """Pull /getAll and shape it for the entities."""
        # Entries created before pump support are lighting hubs.
        device_type = self.entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_LIGHT)
        is_pump = device_type == DEVICE_TYPE_PUMP
        online = True
        poll_started = self.hass.loop.time()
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
            # Not ConfigEntryAuthFailed: it stops polling for good, so a single
            # mistaken rejection would leave the pump unavailable.
            self.entry.async_start_reauth(self.hass)
            raise UpdateFailed(str(err)) from err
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
            return self._hold_commanded(
                {
                    "device_type": DEVICE_TYPE_PUMP,
                    "online": online,
                    "power": power,
                    "pump_speed": speed,
                },
                poll_started,
            )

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

    @callback
    def async_command_sent(self, changes: dict[str, Any]) -> None:
        """Show a command the backend accepted without waiting for a poll."""
        sent = self.hass.loop.time()
        self._commanded.update({key: (val, sent) for key, val in changes.items()})
        self.async_set_updated_data({**self.data, **changes})

    @callback
    def async_command_unconfirmed(self, keys: Iterable[str]) -> None:
        """Rely on the backend again for values whose command is not confirmed."""
        for key in keys:
            self._commanded.pop(key, None)

    def _hold_commanded(
        self, data: dict[str, Any], poll_started: float
    ) -> dict[str, Any]:
        """Keep recent commands when a poll still reports the old values.

        What counts is when the poll started: one that began before the command, or
        during the hold, may be outdated however long its reply took.
        """
        now = self.hass.loop.time()
        self._commanded = {
            key: (value, sent)
            for key, (value, sent) in self._commanded.items()
            if sent + COMMAND_HOLD_SECONDS > poll_started
        }
        stale = {k: v for k, v in self._commanded.items() if data[k] != v[0]}
        if stale:
            # Look again once the hold ends, in case the command was ignored.
            newest = max(sent for _, sent in stale.values())
            delay = max(newest + COMMAND_HOLD_SECONDS - now, 0) + 0.1
            async_call_later(self.hass, delay, self._async_recheck)
        return {**data, **{key: value for key, (value, _) in stale.items()}}

    async def _async_recheck(self, _now: Any) -> None:
        # Not async_request_refresh, which can wait 10 seconds between calls.
        await self.async_refresh()

    async def async_request_refresh_soon(self, delay: float = 0.6) -> None:
        """Schedule a refresh shortly after a write so the UI catches up.

        We give the cloud a moment to reflect the write before polling.
        """
        async_call_later(self.hass, delay, self._async_recheck)
