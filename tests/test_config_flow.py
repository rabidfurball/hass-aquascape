"""Setup, options, re-authentication and migration."""

from homeassistant.config_entries import ConfigEntryState
import pytest

from custom_components.aquascape.const import token_unique_id

from .conftest import FAN, TOKEN

async def _submit(hass, url, token=TOKEN):
    flow = await hass.config_entries.flow.async_init(
        "aquascape", context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"name": "Fountain", "token": token, "base_url": url}
    )
    await hass.async_block_till_done()
    return result


async def test_setup_hides_token_from_unique_id(hass, backend):
    result = await _submit(hass, backend.url)
    assert result["type"] == "create_entry"
    entry = result["result"]
    assert entry.data["device_type"] == "pump"
    assert entry.unique_id == token_unique_id(TOKEN)
    assert TOKEN not in repr(entry)
    assert (await _submit(hass, backend.url))["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("fail", "error"),
    [
        (401, "invalid_auth"),
        ("blynk_bad_token", "invalid_auth"),
        (400, "cannot_connect"),
        ("html", "cannot_connect"),
        ("slow", "cannot_connect"),
    ],
)
async def test_setup_errors(hass, backend, short_timeout, fail, error):
    backend.fail = fail
    assert (await _submit(hass, backend.url))["errors"] == {"base": error}


async def test_options_change_poll_interval(hass, setup_entry):
    entry = await setup_entry()
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] == "form"
    await hass.config_entries.options.async_configure(
        flow["flow_id"], {"scan_interval": 30}
    )
    await hass.async_block_till_done()
    coordinator = hass.data["aquascape"][entry.entry_id]
    assert coordinator.update_interval.total_seconds() == 30


async def test_migration_replaces_token_unique_id(hass, setup_entry):
    entry = await setup_entry(unique_id=TOKEN, minor_version=1)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == token_unique_id(TOKEN)
    assert (entry.version, entry.minor_version) == (1, 2)
    assert entry.data["token"] == TOKEN
    assert hass.states.get(FAN).state == "on"
