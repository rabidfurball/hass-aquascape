"""Setup, options, re-authentication and migration."""

import pytest


from .conftest import TOKEN

async def _submit(hass, url, token=TOKEN):
    flow = await hass.config_entries.flow.async_init(
        "aquascape", context={"source": "user"}
    )
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"name": "Fountain", "token": token, "base_url": url}
    )
    await hass.async_block_till_done()
    return result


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
