"""Fan entity for an Aquascape Smart Pump Receiver."""

from __future__ import annotations

from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import AquascapeAPIError, AquascapeTimeoutError
from .const import (
    CONF_DEVICE_TYPE,
    CONF_NAME,
    DEVICE_TYPE_LIGHT,
    DEVICE_TYPE_PUMP,
    DOMAIN,
    MANUFACTURER,
    PIN_POWER,
    PIN_PUMP_SPEED,
    PUMP_MODEL,
    pump_percentage_to_speed,
    pump_speed_to_percentage,
)
from .coordinator import AquascapeCoordinator

# Power and speed are separate requests, so finish one command before the next.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up a fan entity only for a detected pump receiver."""
    if entry.data.get(CONF_DEVICE_TYPE, DEVICE_TYPE_LIGHT) != DEVICE_TYPE_PUMP:
        return
    coordinator: AquascapeCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([AquascapePumpFan(coordinator)])


class AquascapePumpFan(CoordinatorEntity[AquascapeCoordinator], FanEntity):
    """Expose pump power and speed in HA and HomeKit."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_icon = "mdi:water-pump"
    _attr_speed_count = 10
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: AquascapeCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_pump"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry.entry_id)},
            name=coordinator.entry.data[CONF_NAME],
            manufacturer=MANUFACTURER,
            model=PUMP_MODEL,
        )

    @property
    def available(self) -> bool:
        """Report unavailable while the pump is offline, not its stale state."""
        return super().available and self.coordinator.data["online"]

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.data.get("power"))

    @property
    def percentage(self) -> int | None:
        if not self.is_on:
            return 0
        speed = self.coordinator.data.get("pump_speed")
        return None if speed is None else pump_speed_to_percentage(speed)

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        values = {PIN_POWER: 1}
        if percentage is not None and percentage > 0:
            values[PIN_PUMP_SPEED] = pump_percentage_to_speed(percentage)
        await self._write_pins(values)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._write_pins({PIN_POWER: 0})

    async def async_set_percentage(self, percentage: int) -> None:
        if percentage <= 0:
            await self.async_turn_off()
            return
        values = {} if self.is_on else {PIN_POWER: 1}
        values[PIN_PUMP_SPEED] = pump_percentage_to_speed(percentage)
        await self._write_pins(values)

    async def _write_pins(self, values: dict[str, int]) -> None:
        """Write each pin in turn, then check what the pump really did.

        The check also runs if a write fails or the call is cancelled, because
        an earlier write, or even the failed one, may have been applied.
        """
        try:
            for pin, value in values.items():
                await self._write_pin(pin, value)
        finally:
            await self.coordinator.async_request_refresh_soon()

    async def _write_pin(self, pin: str, value: int) -> None:
        """Write one pin and show it once the backend accepts it."""
        change: dict[str, bool | int] = (
            {"power": value == 1} if pin == PIN_POWER else {"pump_speed": value}
        )
        # An earlier command no longer says what this pin should be.
        self.coordinator.async_command_unconfirmed(change)
        try:
            await self.coordinator.client.write_pin(pin, value)
        except AquascapeTimeoutError as err:
            raise HomeAssistantError(
                f"{err}. The command may still have reached the pump"
            ) from err
        except AquascapeAPIError as err:
            raise HomeAssistantError(str(err)) from err
        self.coordinator.async_command_sent(change)
