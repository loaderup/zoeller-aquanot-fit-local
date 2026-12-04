"""Exercise setup and reload through Home Assistant with synthetic controllers."""

from asyncio import Event, timeout
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from homeassistant import bootstrap, loader
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntries,
    ConfigEntry,
    ConfigEntryState,
)
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from custom_components.aquanot_fit import config_flow, coordinator
from custom_components.aquanot_fit.client import (
    AquaNotReading,
    CannotConnect,
    InvalidResponse,
)
from custom_components.aquanot_fit.const import DOMAIN

# Invented test addresses and identifiers. The fake transport never opens a socket.
_FIRST_ADDRESS = "10.255.230.11"
_MOVED_ADDRESS = "10.255.230.12"
_SECOND_ADDRESS = "10.255.230.13"
_UNREACHABLE_ADDRESS = "10.255.230.14"
_INVALID_RESPONSE_ADDRESS = "10.255.230.15"

_FIRST_READING = AquaNotReading(
    device_id="SYNTHETIC-PUMP-A",
    firmware="1.44",
    battery_voltage=13.04,
    charge_current=0.0,
    motor_current=0.0,
    motor_runtime=15.1,
    system_runtime=321.2,
    operational_float_closed=False,
    high_water_float_closed=True,
    operational_float_count=5,
    high_water_float_count=0,
    pump_running=False,
    charger_active=False,
    alarms=0,
    latched_alarms=0,
    primary_power_missing=False,
)
_MOVED_READING = replace(_FIRST_READING, battery_voltage=13.22)
_SECOND_READING = replace(
    _FIRST_READING,
    device_id="SYNTHETIC-PUMP-B",
    battery_voltage=12.51,
    motor_runtime=86.0,
)


class _ControllerClient:
    """Return scripted telemetry and signal when this instance has polled."""

    def __init__(
        self, readings: dict[str, AquaNotReading | Exception], host: str
    ) -> None:
        self.readings = readings
        self.host = host
        self.reads = 0
        self.did_read = Event()

    async def read(self) -> AquaNotReading:
        self.reads += 1
        self.did_read.set()
        result = self.readings[self.host]
        if isinstance(result, Exception):
            raise result
        return result

    async def wait_for_reads(self, count: int) -> None:
        async with timeout(6):
            while self.reads < count:
                self.did_read.clear()
                await self.did_read.wait()


class ConfigFlowTests(IsolatedAsyncioTestCase):
    """Verify actual config entries, registry entities and coordinator lifecycles."""

    async def asyncSetUp(self) -> None:
        config_dir = self.enterContext(TemporaryDirectory())
        components = Path(config_dir) / "custom_components"
        components.mkdir()
        source = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
        (components / DOMAIN).symlink_to(source, target_is_directory=True)

        self.hass = HomeAssistant(config_dir)
        self.addAsyncCleanup(self.hass.async_stop, force=True)
        self.hass.config.skip_pip = True
        loader.async_setup(self.hass)
        self.hass.config_entries = ConfigEntries(self.hass, {})
        self.assertTrue(await bootstrap.async_load_base_functionality(self.hass))

        self.readings: dict[str, AquaNotReading | Exception] = {
            _FIRST_ADDRESS: _FIRST_READING,
            _MOVED_ADDRESS: _MOVED_READING,
            _SECOND_ADDRESS: _SECOND_READING,
            _UNREACHABLE_ADDRESS: CannotConnect("Synthetic connection failure"),
            _INVALID_RESPONSE_ADDRESS: InvalidResponse("Synthetic invalid telemetry"),
        }
        self.clients: dict[str, list[_ControllerClient]] = {}
        for module in (config_flow, coordinator):
            self.enterContext(patch.object(module, "async_get_clientsession"))
            self.enterContext(patch.object(module, "AquaNotClient", self._client))
        self.enterContext(patch.object(coordinator, "POLL_INTERVAL", None))

        # The diagnostics UI is tested separately. Use real entity platforms
        # and config entries without starting an HTTP server or frontend.
        for dependency in ("http", "panel_custom", "websocket_api"):
            self.hass.config.components.add(dependency)
        with patch("custom_components.aquanot_fit.async_setup", return_value=True):
            self.assertTrue(await async_setup_component(self.hass, DOMAIN, {}))
        self.addAsyncCleanup(self._unload_entries)

    async def _unload_entries(self) -> None:
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            if entry.state is ConfigEntryState.LOADED:
                await self.hass.config_entries.async_unload(entry.entry_id)

    def _client(self, _session: object, host: str) -> _ControllerClient:
        client = _ControllerClient(self.readings, host)
        self.clients.setdefault(host, []).append(client)
        return client

    async def _user_flow(self) -> str:
        result = await self.hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
        self.assertEqual(result["type"], FlowResultType.FORM)
        self.assertEqual(result["step_id"], "user")
        return result["flow_id"]

    async def _add_pump(self, host: str) -> ConfigEntry:
        result = await self.hass.config_entries.flow.async_configure(
            await self._user_flow(), {CONF_HOST: host}
        )
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        entry = result["result"]
        await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        return entry

    def _entity_ids(self, entry: ConfigEntry) -> dict[str, str]:
        return {
            record.unique_id: record.entity_id
            for record in er.async_entries_for_config_entry(
                er.async_get(self.hass), entry.entry_id
            )
        }

    async def test_setup_recovers_from_errors_and_rejects_duplicate_pump(self) -> None:
        flow_id = await self._user_flow()
        for host, errors in (
            ("not-an-address", {CONF_HOST: "invalid_host"}),
            (_UNREACHABLE_ADDRESS, {"base": "cannot_connect"}),
            (_INVALID_RESPONSE_ADDRESS, {"base": "invalid_response"}),
        ):
            with self.subTest(host=host):
                result = await self.hass.config_entries.flow.async_configure(
                    flow_id, {CONF_HOST: host}
                )
                self.assertEqual(result["type"], FlowResultType.FORM)
                self.assertEqual(result["errors"], errors)
                self.assertEqual(self.hass.config_entries.async_entries(DOMAIN), [])

        result = await self.hass.config_entries.flow.async_configure(
            flow_id, {CONF_HOST: _FIRST_ADDRESS}
        )
        self.assertEqual(result["type"], FlowResultType.CREATE_ENTRY)
        entry = result["result"]
        await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual(entry.state, ConfigEntryState.LOADED)
        self.assertEqual(entry.unique_id, _FIRST_READING.device_id)
        self.assertEqual(entry.data[CONF_HOST], _FIRST_ADDRESS)
        self.assertTrue(self._entity_ids(entry))

        duplicate = await self.hass.config_entries.flow.async_configure(
            await self._user_flow(), {CONF_HOST: _MOVED_ADDRESS}
        )
        self.assertEqual(duplicate["type"], FlowResultType.ABORT)
        self.assertEqual(duplicate["reason"], "already_configured")
        self.assertEqual(self.hass.config_entries.async_entries(DOMAIN), [entry])

    async def test_reconfigure_keeps_two_pumps_and_their_history_separate(self) -> None:
        first = await self._add_pump(_FIRST_ADDRESS)
        second = await self._add_pump(_SECOND_ADDRESS)
        first_ids = self._entity_ids(first)
        second_ids = self._entity_ids(second)
        self.assertTrue(first_ids)
        self.assertTrue(second_ids)
        self.assertTrue(first_ids.keys().isdisjoint(second_ids.keys()))
        self.assertTrue(set(first_ids.values()).isdisjoint(second_ids.values()))

        first_coordinator = first.runtime_data
        second_coordinator = second.runtime_data
        await first_coordinator.async_refresh()
        first_polls = first_coordinator.poll_success_last_24h.successful_polls
        second_polls = second_coordinator.poll_success_last_24h.successful_polls
        self.assertGreater(first_polls, second_polls)
        flow = await self.hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": first.entry_id}
        )
        self.assertEqual(flow["type"], FlowResultType.FORM)
        self.assertEqual(flow["step_id"], "reconfigure")
        for host, message in (
            (_UNREACHABLE_ADDRESS, "cannot_connect"),
            (_SECOND_ADDRESS, "different_device"),
        ):
            with self.subTest(host=host):
                result = await self.hass.config_entries.flow.async_configure(
                    flow["flow_id"], {CONF_HOST: host}
                )
                self.assertEqual(result["type"], FlowResultType.FORM)
                self.assertEqual(result["errors"], {"base": message})
                self.assertEqual(first.data[CONF_HOST], _FIRST_ADDRESS)
                self.assertIs(first.runtime_data, first_coordinator)

        result = await self.hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_HOST: _MOVED_ADDRESS}
        )
        self.assertEqual(result["type"], FlowResultType.ABORT)
        self.assertEqual(result["reason"], "reconfigure_successful")
        await self.hass.async_block_till_done(wait_background_tasks=True)
        self.assertEqual(first.state, ConfigEntryState.LOADED)
        self.assertEqual(first.data[CONF_HOST], _MOVED_ADDRESS)
        self.assertEqual(first.unique_id, _FIRST_READING.device_id)
        self.assertEqual(self._entity_ids(first), first_ids)
        self.assertEqual(self._entity_ids(second), second_ids)
        self.assertIsNot(first.runtime_data, first_coordinator)
        self.assertIs(second.runtime_data, second_coordinator)
        self.assertEqual(first.runtime_data.data, _MOVED_READING)
        self.assertEqual(second.runtime_data.data, _SECOND_READING)
        self.assertEqual(
            first.runtime_data.poll_success_last_24h.successful_polls, first_polls + 1
        )
        self.assertEqual(
            second.runtime_data.poll_success_last_24h.successful_polls, second_polls
        )

    async def test_reload_cancels_previous_poller(self) -> None:
        with patch.object(coordinator, "POLL_INTERVAL", timedelta(seconds=1)):
            entry = await self._add_pump(_FIRST_ADDRESS)
            original_client = self.clients[_FIRST_ADDRESS][-1]
            await original_client.wait_for_reads(2)

            self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
            original_count = original_client.reads
            current_client = self.clients[_FIRST_ADDRESS][-1]
            self.assertIsNot(current_client, original_client)
            await current_client.wait_for_reads(3)
            self.assertEqual(original_client.reads, original_count)
