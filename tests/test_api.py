"""The API client on its own."""

from aiohttp import ClientError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from yarl import URL

from custom_components.aquascape.api import AquascapeAPIError, AquascapeClient

from .conftest import TOKEN


@pytest.mark.parametrize("token", ["plainTOKEN", "a/b=cTOKEN", "a:b@c&dTOKEN"])
async def test_errors_never_contain_the_token(hass, monkeypatch, token):
    session = async_get_clientsession(hass)

    def fail(url, **kwargs):
        # aiohttp puts the URL, in its own encoding, in some error messages.
        raise ClientError(f"Failed: {URL(url)}")

    monkeypatch.setattr(session, "get", fail)
    client = AquascapeClient(session, token, "https://example.com")
    with pytest.raises(AquascapeAPIError) as err:
        await client.get_all()
    assert "TOKEN" not in str(err.value)
    assert err.value.__suppress_context__  # keeps it out of logged tracebacks


async def test_redirects_are_not_followed(hass, backend):
    backend.fail = "loop"
    client = AquascapeClient(async_get_clientsession(hass), TOKEN, backend.url)
    with pytest.raises(AquascapeAPIError, match="HTTP 302"):
        await client.write_pin("V1", 1)
    assert backend.requests == ["update"]
