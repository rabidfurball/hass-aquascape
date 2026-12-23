"""Pump state, commands and error handling."""



from .conftest import FAN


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
    assert backend.writes == [{"V2": "8"}, {"V1": "0"}, {"V1": "1", "V2": "3"}]


async def test_real_off_is_still_off(hass, backend, setup_entry):
    entry = await setup_entry()
    backend.pins["v1"] = 0
    await _poll(hass, entry)
    assert hass.states.get(FAN).state == "off"


async def test_light_does_not_check_connection(hass, backend, setup_entry):
    backend.pins = {"v1": 1, "v2": 50, "v3": "255\x000\x000\x00true", "v8": 1}
    backend.fail, backend.fail_on = 500, {"isHardwareConnected"}
    await setup_entry("light")
    assert hass.states.get("light.fountain").state == "on"
