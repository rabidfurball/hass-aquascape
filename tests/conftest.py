"""Fixtures: a fake Aquascape backend on localhost. No real device or token."""

import asyncio
from pathlib import Path
import sys
from types import ModuleType

from aiohttp import ClientTimeout, web
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

# Make Home Assistant load this checkout's custom_components directory.
_package = ModuleType("custom_components")
_package.__path__ = [str(Path(__file__).parents[1] / "custom_components")]
sys.modules["custom_components"] = _package

TOKEN = "FAKETOKENfaketokenFAKETOKEN12345"
FAN = "fan.fountain"


class FakeBackend:
    """Imitates the endpoints the integration calls."""

    def __init__(self) -> None:
        self.pins = {"v1": 1, "v2": 5, "v10": 30, "v15": 80}
        self.online = True
        self.fail: int | str | None = None
        self.fail_on = {"getAll", "isHardwareConnected", "update"}
        self.valid_tokens = {TOKEN}
        self.writes: list[dict[str, str]] = []
        self.status_text: str | None = None  # overrides the connection reply
        self.apply_writes = True
        self.requests: list[str] = []
        self.hold_reply: asyncio.Event | None = None  # delays getAll replies
        self.url = ""

    @staticmethod
    def _bad_token() -> web.Response:
        return web.Response(status=400, text='{"error":{"message":"Invalid token."}}')

    async def handle(self, request: web.Request) -> web.Response:
        endpoint = request.path.rsplit("/", 1)[1]
        self.requests.append(endpoint)
        if request.query.get("token") not in self.valid_tokens:
            return self._bad_token()
        if endpoint == "update":
            write = {k: v for k, v in request.query.items() if k != "token"}
            self.writes.append(write)
            if self.apply_writes and self.fail in (None, "slow", "drop"):
                # Like the real backend, apply only the first pin of a request.
                pin, value = next(iter(write.items()))
                self.pins[pin.lower()] = value
        if endpoint in self.fail_on:
            if self.fail == "slow":
                await asyncio.sleep(0.6)
            elif self.fail == "drop":
                request.transport.close()
            elif self.fail == "loop":
                raise web.HTTPFound(str(request.rel_url))
            elif self.fail == "html":
                return web.Response(text="<html>Maintenance</html>")
            elif self.fail == "blynk_bad_token":
                return self._bad_token()
            elif isinstance(self.fail, int):
                return web.Response(status=self.fail)
        if endpoint == "getAll":
            pins = dict(self.pins)
            if self.hold_reply is not None:
                await self.hold_reply.wait()
            return web.json_response(pins)
        if endpoint == "isHardwareConnected":
            return web.Response(text=self.status_text or str(self.online).lower())
        return web.Response()


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def backend(socket_enabled):
    fake = FakeBackend()
    app = web.Application()
    app.router.add_get("/external/api/{endpoint}", fake.handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    fake.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    yield fake
    await asyncio.sleep(0.65)  # let slow replies and delayed refreshes finish
    await runner.cleanup()


@pytest.fixture
def short_timeout(monkeypatch):
    from custom_components.aquascape import api

    monkeypatch.setattr(api, "REQUEST_TIMEOUT", ClientTimeout(total=0.2))


@pytest.fixture
def make_entry(hass, backend):
    def make(device_type: str = "pump", **kwargs) -> MockConfigEntry:
        entry = MockConfigEntry(
            domain="aquascape",
            title="Fountain",
            data={
                "name": "Fountain",
                "token": TOKEN,
                "base_url": backend.url,
                "device_type": device_type,
            },
            **{"unique_id": "device-id", "minor_version": 2, **kwargs},
        )
        entry.add_to_hass(hass)
        return entry

    return make


@pytest.fixture
def setup_entry(hass, make_entry):
    async def setup(*args, **kwargs) -> MockConfigEntry:
        entry = make_entry(*args, **kwargs)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return setup
