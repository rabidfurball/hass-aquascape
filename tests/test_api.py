"""The API client on its own."""

from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest

from custom_components.aquascape.api import AquascapeAPIError, AquascapeClient


@pytest.mark.parametrize("token", ["plainTOKEN", "a/b=cTOKEN", "a:b@c&dTOKEN"])
async def test_errors_never_contain_the_token(hass, backend, token):
    backend.valid_tokens = {token}
    backend.fail = "loop"
    client = AquascapeClient(async_get_clientsession(hass), token, backend.url)
    with pytest.raises(AquascapeAPIError) as err:
        await client.get_all()
    assert "TOKEN" not in str(err.value)
