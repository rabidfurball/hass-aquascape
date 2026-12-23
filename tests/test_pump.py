"""Pump state, commands and error handling."""

import asyncio
from datetime import timedelta
import logging

from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.aquascape import coordinator as coordinator_module
from custom_components.aquascape.api import AquascapeAPIError

from .conftest import FAN, TOKEN


async def _poll(hass, entry):
    await hass.data["aquascape"][entry.entry_id].async_refresh()
    await hass.async_block_till_done()


async def _call(hass, service, **data):
    await hass.services.async_call(
        "fan", service, {"entity_id": FAN, **data}, blocking=True
    )


async def test_state_and_commands(hass, backend, setup_entry):
    await setup_entry()
    assert hass.states.get(FAN).state == "on"
    assert hass.states.get(FAN).attributes["percentage"] == 50

    await _call(hass, "set_percentage", percentage=80)
    await _call(hass, "turn_off")
    await _call(hass, "turn_on", percentage=30)
    assert backend.writes == [
        {"V1": "1"},
        {"V2": "8"},
        {"V1": "0"},
        {"V1": "1"},
        {"V2": "3"},
    ]


async def test_offline_pump_is_unavailable_and_recovers(hass, backend, setup_entry):
    entry = await setup_entry()
    backend.online = False
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "unavailable"

    backend.online = True
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "on"


async def test_starts_up_while_pump_is_offline(hass, backend, setup_entry):
    backend.online = False
    await setup_entry()
    assert hass.states.get(FAN).state == "unavailable"


@pytest.mark.parametrize(
    "pins", [{}, {"v2": 5}, {"v1": None, "v2": 5}, {"v1": "x"}, {"error": "x"}, []]
)
async def test_unusable_power_is_not_off(hass, backend, setup_entry, pins):
    entry = await setup_entry()
    backend.pins = pins
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "unavailable"


async def test_real_off_is_still_off(hass, backend, setup_entry):
    entry = await setup_entry()
    backend.pins["v1"] = 0
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "off"


async def test_missing_speed_is_unknown(hass, backend, setup_entry):
    entry = await setup_entry()
    del backend.pins["v2"]
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "on"
    assert hass.states.get(FAN).attributes["percentage"] is None


async def test_slow_command_explains_itself_and_rechecks(
    hass, backend, setup_entry, short_timeout
):
    await setup_entry()
    backend.fail, backend.fail_on = "slow", {"update"}
    with pytest.raises(HomeAssistantError, match="may still have reached the pump"):
        await _call(hass, "turn_off")
    assert backend.writes == [{"V1": "0"}]
    await asyncio.sleep(0.8)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == "off"


def test_production_timeout():
    from custom_components.aquascape import api

    assert api.REQUEST_TIMEOUT.total == 10


@pytest.mark.parametrize("fail", [400, 403, 500, "loop", "html", "slow"])
async def test_poll_errors_are_unavailable_without_leaking_token(
    hass, backend, setup_entry, short_timeout, caplog, fail
):
    caplog.set_level(logging.DEBUG)
    entry = await setup_entry()
    backend.fail = fail
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "unavailable"
    assert not hass.config_entries.flow.async_progress()
    assert "Error fetching" in caplog.text
    assert "Unexpected error" not in caplog.text
    assert TOKEN not in caplog.text


async def test_command_error_does_not_leak_token(hass, backend, setup_entry):
    await setup_entry()
    backend.fail = "loop"
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "turn_off")
    assert TOKEN not in str(err.value)
    assert "TooManyRedirects" in str(err.value)


async def test_light_does_not_check_connection(hass, backend, setup_entry):
    backend.pins = {"v1": 1, "v2": 50, "v3": "255\x000\x000\x00true", "v8": 1}
    backend.fail, backend.fail_on = 500, {"isHardwareConnected"}
    await setup_entry("light")
    assert hass.states.get("light.fountain").state == "on"


async def test_zero_speed_turns_pump_off(hass, backend, setup_entry):
    await setup_entry()
    await _call(hass, "set_percentage", percentage=0)
    assert backend.writes == [{"V1": "0"}]
    assert hass.states.get(FAN).state == "off"


async def test_speed_while_off_turns_pump_on(hass, backend, setup_entry):
    backend.pins["v1"] = 0
    await setup_entry()
    await _call(hass, "set_percentage", percentage=70)
    assert backend.writes == [{"V1": "1"}, {"V2": "7"}]
    assert (backend.pins["v1"], backend.pins["v2"]) == ("1", "7")
    await asyncio.sleep(5.5)  # past the hold, so this is the backend's answer
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == "on"
    assert hass.states.get(FAN).attributes["percentage"] == 70


async def test_turn_on_with_speed_applies_both(hass, backend, setup_entry):
    entry = await setup_entry()
    await _call(hass, "turn_on", percentage=40)
    assert (backend.pins["v1"], backend.pins["v2"]) == ("1", "4")
    await _poll(hass, entry)
    assert hass.states.get(FAN).attributes["percentage"] == 40


async def test_failure_between_power_and_speed(
    hass, backend, setup_entry, monkeypatch
):
    backend.pins["v1"] = 0
    entry = await setup_entry()
    client = hass.data["aquascape"][entry.entry_id].client
    write_pin = client.write_pin

    async def fail_on_speed(pin, value):
        if pin == "V2":
            raise AquascapeAPIError("Backend error: HTTP 500")
        await write_pin(pin, value)

    monkeypatch.setattr(client, "write_pin", fail_on_speed)
    with pytest.raises(HomeAssistantError, match="HTTP 500"):
        await _call(hass, "set_percentage", percentage=70)
    assert hass.states.get(FAN).state == "on"
    assert hass.states.get(FAN).attributes["percentage"] == 50


@pytest.mark.parametrize("problem", [400, 500, "loop", "slow", "odd text"])
async def test_unknown_connection_is_unavailable(
    hass, backend, setup_entry, short_timeout, problem
):
    entry = await setup_entry()
    if problem == "odd text":
        backend.status_text = "maybe"
    else:
        backend.fail, backend.fail_on = problem, {"isHardwareConnected"}
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "unavailable"

    backend.fail = backend.status_text = None
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "on"


async def test_command_during_poll_is_not_overwritten(
    hass, backend, setup_entry, monkeypatch
):
    monkeypatch.setattr(coordinator_module, "COMMAND_HOLD_SECONDS", 0.4)
    entry = await setup_entry()
    backend.hold_reply = asyncio.Event()
    backend.requests.clear()
    poll = hass.async_create_task(_poll(hass, entry))
    while "getAll" not in backend.requests:
        await asyncio.sleep(0.01)

    await _call(hass, "turn_off")
    await asyncio.sleep(0.5)  # longer than the hold
    backend.hold_reply.set()
    await poll
    assert hass.states.get(FAN).state == "off"


async def test_lagging_backend_does_not_flip_state(
    hass, backend, setup_entry, monkeypatch
):
    monkeypatch.setattr(coordinator_module, "COMMAND_HOLD_SECONDS", 1)
    entry = await setup_entry()
    backend.apply_writes = False
    await _call(hass, "turn_off")
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "off"

    # The backend catches up, and its answer is used from then on.
    backend.pins["v1"] = 0
    await asyncio.sleep(1.1)
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "off"
    backend.pins["v1"] = 1
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "on"


async def test_ignored_command_is_corrected(hass, backend, setup_entry, monkeypatch):
    monkeypatch.setattr(coordinator_module, "COMMAND_HOLD_SECONDS", 0.3)
    await setup_entry()
    backend.apply_writes = False
    await _call(hass, "turn_off")
    assert hass.states.get(FAN).state == "off"
    await asyncio.sleep(0.8)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == "on"


async def test_disagreeing_poll_schedules_its_own_recheck(
    hass, backend, setup_entry, monkeypatch
):
    monkeypatch.setattr(coordinator_module, "COMMAND_HOLD_SECONDS", 1)
    await setup_entry()
    backend.apply_writes = False
    await _call(hass, "turn_off")
    await asyncio.sleep(0.8)
    assert hass.states.get(FAN).state == "off"
    await asyncio.sleep(0.5)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == "on"


async def test_automation_sees_ignored_command_within_ten_seconds(
    hass, backend, setup_entry
):
    """Automations wait about 10 seconds, then retry if the fan did not change."""
    await setup_entry()
    backend.apply_writes = False
    await _call(hass, "turn_off")
    await asyncio.sleep(1)
    assert hass.states.get(FAN).state == "off"
    await asyncio.sleep(5)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == "on"


async def test_timed_out_command_is_not_held_against_backend(
    hass, backend, setup_entry, short_timeout
):
    entry = await setup_entry()
    await _call(hass, "turn_off")
    backend.fail, backend.fail_on = "slow", {"update"}
    with pytest.raises(HomeAssistantError):
        await _call(hass, "turn_on")
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "on"


async def test_no_recheck_after_unload(hass, backend, setup_entry):
    entry = await setup_entry()
    await _call(hass, "turn_off")
    assert await hass.config_entries.async_unload(entry.entry_id)
    backend.requests.clear()
    await asyncio.sleep(0.8)
    await hass.async_block_till_done()
    assert backend.requests == []


async def test_remove_just_after_command(hass, backend, setup_entry):
    entry = await setup_entry()
    await _call(hass, "turn_off")
    await hass.config_entries.async_remove(entry.entry_id)
    backend.requests.clear()
    await asyncio.sleep(0.8)
    assert backend.requests == []
    assert hass.states.get(FAN) is None


@pytest.mark.parametrize("fail", [401, 403, "blynk_bad_token"])
async def test_recovers_after_a_mistaken_rejection(hass, backend, setup_entry, fail):
    entry = await setup_entry()
    hass.data["aquascape"][entry.entry_id].update_interval = timedelta(seconds=0.5)
    backend.fail = fail
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "unavailable"

    backend.fail = None
    await asyncio.sleep(2)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == "on"


@pytest.mark.parametrize("problem", ["speed fails", "interrupted"])
async def test_half_finished_command_is_verified(
    hass, backend, setup_entry, monkeypatch, problem
):
    """Power is accepted but ignored, and the speed never gets through."""
    monkeypatch.setattr(coordinator_module, "COMMAND_HOLD_SECONDS", 0.3)
    backend.pins["v1"] = 0
    entry = await setup_entry()
    backend.apply_writes = False
    client = hass.data["aquascape"][entry.entry_id].client
    write_pin = client.write_pin
    speed_started = asyncio.Event()

    async def block_speed(pin, value):
        if pin == "V2":
            speed_started.set()
            if problem == "speed fails":
                raise AquascapeAPIError("Backend error: HTTP 500")
            await asyncio.Event().wait()
        await write_pin(pin, value)

    monkeypatch.setattr(client, "write_pin", block_speed)
    command = asyncio.create_task(_call(hass, "turn_on", percentage=50))
    await speed_started.wait()
    if problem == "interrupted":
        command.cancel()
    with pytest.raises((HomeAssistantError, asyncio.CancelledError)):
        await command
    await asyncio.sleep(0.8)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == "off"


async def test_dropped_connection_is_verified(hass, backend, setup_entry):
    await setup_entry()
    backend.fail, backend.fail_on = "drop", {"update"}
    with pytest.raises(HomeAssistantError):
        await _call(hass, "turn_off")
    assert backend.pins["v1"] == "0"
    await asyncio.sleep(0.8)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == "off"


async def test_newest_command_wins(hass, backend, setup_entry, monkeypatch):
    backend.pins["v1"] = 0
    entry = await setup_entry()
    client = hass.data["aquascape"][entry.entry_id].client
    write_pin = client.write_pin
    first_power_sent = asyncio.Event()

    async def slow_first_reply(pin, value):
        await write_pin(pin, value)
        if not first_power_sent.is_set():
            first_power_sent.set()
            await asyncio.sleep(0.3)

    monkeypatch.setattr(client, "write_pin", slow_first_reply)
    older = asyncio.create_task(_call(hass, "turn_on", percentage=10))
    await first_power_sent.wait()
    await _call(hass, "turn_on", percentage=80)
    await older
    assert backend.pins["v2"] == "8"
    assert hass.states.get(FAN).attributes["percentage"] == 80


async def test_slow_poll_from_during_the_hold_is_not_trusted(
    hass, backend, setup_entry, monkeypatch
):
    monkeypatch.setattr(coordinator_module, "COMMAND_HOLD_SECONDS", 0.3)
    entry = await setup_entry()
    backend.apply_writes = False
    await _call(hass, "turn_off")
    backend.hold_reply = asyncio.Event()
    backend.requests.clear()
    poll = hass.async_create_task(_poll(hass, entry))
    while "getAll" not in backend.requests:
        await asyncio.sleep(0.01)

    backend.pins["v1"] = 0  # applied after that poll read the old value
    await asyncio.sleep(0.4)
    backend.hold_reply.set()
    await poll
    assert hass.states.get(FAN).state == "off"
    await asyncio.sleep(0.5)
    await hass.async_block_till_done()
    assert hass.states.get(FAN).state == "off"


async def test_speed_turns_on_a_pump_switched_off_elsewhere(
    hass, backend, setup_entry
):
    await setup_entry()
    backend.pins["v1"] = 0  # turned off in the Aquascape app since the last poll
    await _call(hass, "set_percentage", percentage=70)
    assert (backend.pins["v1"], backend.pins["v2"]) == ("1", "7")
