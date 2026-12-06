"""Check live alarms and retained displays using synthetic pump readings."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory
from types import MappingProxyType, SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.config_entries import SOURCE_USER, ConfigEntry
from homeassistant.core import HomeAssistant

from custom_components.aquanot_fit import PLATFORMS, async_setup_entry
from custom_components.aquanot_fit.binary_sensor import (
    BINARY_SENSORS,
    AquaNotBinarySensor,
    AquaNotConnectivitySensor,
)
from custom_components.aquanot_fit.client import AquaNotReading, CannotConnect
from custom_components.aquanot_fit.coordinator import AquaNotCoordinator
from custom_components.aquanot_fit.sensor import (
    DISPLAY_SENSORS,
    SENSORS,
    AquaNotConnectionSensor,
    AquaNotDisplaySensor,
    AquaNotPollFailureSensor,
    AquaNotSensor,
)

_IDLE = AquaNotReading(
    device_id="SYNTHETIC-IDLE-DEVICE",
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


class AlarmEntityTests(TestCase):
    def states(self, **changes: bool | int) -> dict[str, bool]:
        reading = replace(_IDLE, **changes)
        return {sensor.key: sensor.is_on_fn(reading) for sensor in BINARY_SENSORS}

    def test_idle_does_not_report_problems(self) -> None:
        states = self.states()
        self.assertFalse(states["pump_running"])
        self.assertFalse(states["active_alarm"])
        self.assertFalse(states["latched_alarm"])

    def test_normal_float_and_cycle_events_are_not_alarms(self) -> None:
        states = self.states(alarms=0x0110, latched_alarms=0x0110, pump_running=True)
        self.assertTrue(states["pump_running"])
        self.assertFalse(states["active_alarm"])
        self.assertFalse(states["latched_alarm"])

    def test_high_water_and_missing_float_are_reported_together(self) -> None:
        states = self.states(alarms=0x0420, high_water_float_closed=False)
        self.assertTrue(states["high_water"])
        self.assertTrue(states["float_fault"])
        self.assertTrue(states["active_alarm"])

    def test_latched_high_water_does_not_report_an_active_alarm(self) -> None:
        states = self.states(latched_alarms=0x0020)
        self.assertTrue(states["latched_alarm"])
        self.assertFalse(states["high_water"])
        self.assertFalse(states["active_alarm"])

    def test_generic_alarm_recognizes_battery_fault_and_ignores_reserved_bits(
        self,
    ) -> None:
        known_fault = self.states(alarms=0x0800)
        self.assertTrue(known_fault["active_alarm"])
        self.assertFalse(known_fault["low_battery"])
        unknown_flag = self.states(alarms=0x8000, latched_alarms=0x8000)
        self.assertFalse(unknown_flag["active_alarm"])
        self.assertFalse(unknown_flag["latched_alarm"])

    def test_bad_battery_reports_only_current_battery_faults(self) -> None:
        for alarm in (0x0002, 0x0008, 0x0800):
            with self.subTest(alarm=alarm):
                self.assertTrue(self.states(alarms=alarm)["bad_battery"])

        other_alarms = self.states(alarms=0x4425, latched_alarms=0x080A)
        self.assertTrue(other_alarms["low_battery"])
        self.assertTrue(other_alarms["active_alarm"])
        self.assertFalse(other_alarms["bad_battery"])

    def test_pump_and_power_faults_are_independent(self) -> None:
        states = self.states(alarms=0x4000, primary_power_missing=True)
        self.assertTrue(states["pump_fault"])
        self.assertTrue(states["ac_power_missing"])
        self.assertTrue(states["active_alarm"])


class TelemetryAvailabilityTests(IsolatedAsyncioTestCase):
    def _make_coordinator(self) -> AquaNotCoordinator:
        hass = HomeAssistant(self.enterContext(TemporaryDirectory()))
        entry = SimpleNamespace(
            entry_id="synthetic-gap-entry",
            data={"host": "192.168.25.67"},
            pref_disable_polling=True,
            async_on_unload=Mock(),
        )
        with patch("custom_components.aquanot_fit.coordinator.async_get_clientsession"):
            coordinator = AquaNotCoordinator(hass, entry, _IDLE.device_id)
        self.addAsyncCleanup(coordinator.async_shutdown)
        return coordinator

    async def test_grace_keeps_last_verified_alarm_until_two_minutes(self) -> None:
        coordinator = self._make_coordinator()
        active = replace(_IDLE, alarms=0x0020)
        different_device = replace(_IDLE, device_id="DIFFERENT-DEVICE")
        coordinator._client.read = AsyncMock(
            side_effect=[
                active,
                CannotConnect("synthetic timeout"),
                different_device,
                CannotConnect("synthetic timeout"),
                different_device,
                CannotConnect("synthetic timeout"),
                _IDLE,
            ],
        )
        updates = []
        self.addCleanup(
            coordinator.async_add_listener(lambda: updates.append(coordinator.status))
        )

        with patch("custom_components.aquanot_fit.coordinator.monotonic") as clock:
            clock.return_value = 100
            await coordinator.async_refresh()
            verified_at = coordinator.last_successful_reading
            display = AquaNotDisplaySensor(
                coordinator,
                next(
                    sensor
                    for sensor in DISPLAY_SENSORS
                    if sensor.key == "battery_voltage_display"
                ),
            )
            numeric = AquaNotSensor(
                coordinator,
                next(sensor for sensor in SENSORS if sensor.key == "battery_voltage"),
            )
            alarm = AquaNotBinarySensor(
                coordinator,
                next(
                    sensor for sensor in BINARY_SENSORS if sensor.key == "active_alarm"
                ),
            )
            connection = AquaNotConnectionSensor(coordinator)
            connectivity = AquaNotConnectivitySensor(coordinator)
            self.assertEqual(display.native_value, "13.04 V")
            self.assertEqual(connection.native_value, "Live")
            self.assertTrue(connectivity.is_on)
            self.assertTrue(alarm.is_on)

            clock.return_value = 120
            with self.assertLogs("custom_components.aquanot_fit.coordinator"):
                await coordinator.async_refresh()
            self.assertTrue(display.available)
            self.assertEqual(display.native_value, "13.04 V")
            self.assertEqual(connection.native_value, "Live")
            self.assertTrue(connectivity.is_on)
            self.assertTrue(numeric.available)
            self.assertEqual(numeric.native_value, 13.04)
            self.assertTrue(alarm.available)
            self.assertTrue(alarm.is_on)

            clock.return_value = 159.999
            await coordinator.async_refresh()
            self.assertIs(coordinator.data, active)
            self.assertEqual(coordinator.last_successful_reading, verified_at)
            self.assertEqual(connection.native_value, "Live")

            clock.return_value = 160
            await coordinator.async_refresh()
            self.assertEqual(display.native_value, "13.04 V · last known")
            self.assertTrue(connection.native_value.startswith("Stale"))
            self.assertTrue(connectivity.is_on)
            self.assertTrue(numeric.available)
            self.assertTrue(alarm.available)
            self.assertTrue(alarm.is_on)

            clock.return_value = 219.999
            await coordinator.async_refresh()
            self.assertIs(coordinator.data, active)
            self.assertEqual(coordinator.last_successful_reading, verified_at)
            self.assertTrue(connection.native_value.startswith("Stale"))
            self.assertTrue(connectivity.is_on)
            self.assertTrue(numeric.available)
            self.assertTrue(alarm.available)
            self.assertTrue(alarm.is_on)

            clock.return_value = 220
            await coordinator.async_refresh()
            self.assertTrue(connection.native_value.startswith("Offline"))
            self.assertTrue(connectivity.available)
            self.assertFalse(connectivity.is_on)
            self.assertFalse(numeric.available)
            self.assertFalse(alarm.available)
            self.assertEqual(display.native_value, "13.04 V · last known")

            clock.return_value = 230
            await coordinator.async_refresh()
            self.assertEqual(display.native_value, "13.04 V")
            self.assertEqual(connection.native_value, "Live")
            self.assertTrue(connectivity.is_on)
            self.assertTrue(alarm.available)
            self.assertFalse(alarm.is_on)

        self.assertEqual(
            updates, ["live", "live", "live", "stale", "stale", "offline", "live"]
        )

    async def test_status_deadlines_notify_without_polling(self) -> None:
        coordinator = self._make_coordinator()
        coordinator._client.read = AsyncMock(return_value=_IDLE)
        connectivity = AquaNotConnectivitySensor(coordinator)
        updates = []
        self.addCleanup(
            coordinator.async_add_listener(
                lambda: updates.append((coordinator.status, connectivity.is_on))
            )
        )
        loop = coordinator.hass.loop
        call_later = loop.call_later
        timers = []

        def record_timer(delay, action, *args, **kwargs):
            if getattr(action, "__self__", None) is coordinator:
                timer = SimpleNamespace(
                    delay=delay, run=lambda: action(*args), handle=Mock()
                )
                timers.append(timer)
                return timer.handle
            return call_later(delay, action, *args, **kwargs)

        with (
            patch("custom_components.aquanot_fit.coordinator.monotonic") as clock,
            patch.object(loop, "call_later", side_effect=record_timer),
        ):
            clock.return_value = 100
            await coordinator.async_refresh()
            self.assertEqual(len(timers), 1)
            self.assertEqual(timers[0].delay, 60)

            clock.return_value = 145
            await coordinator.async_refresh()
            timers[0].handle.cancel.assert_called_once()
            self.assertEqual(len(timers), 2)
            self.assertEqual(timers[1].delay, 60)

            clock.return_value = 204.5
            timers[1].run()
            self.assertTrue(connectivity.is_on)
            self.assertEqual(coordinator.status, "live")
            self.assertEqual(len(updates), 2)
            self.assertEqual(len(timers), 3)
            self.assertEqual(timers[2].delay, 0.5)

            clock.return_value = 205
            timers[2].run()
            self.assertEqual(updates[-1], ("stale", True))
            self.assertEqual(len(timers), 4)
            self.assertEqual(timers[3].delay, 60)

            clock.return_value = 265
            timers[3].run()
            self.assertEqual(updates[-1], ("offline", False))
            self.assertEqual(coordinator._client.read.await_count, 2)
            self.assertEqual(coordinator.poll_diagnostics["failed_polls"], 0)

            clock.return_value = 270
            await coordinator.async_refresh()
            self.assertEqual(updates[-1], ("live", True))

            clock.return_value = 330
            timers[-1].run()
            self.assertEqual(updates[-1], ("stale", True))
            pending_offline = timers[-1]

            clock.return_value = 340
            await coordinator.async_refresh()
            pending_offline.handle.cancel.assert_called_once()
            self.assertEqual(updates[-1], ("live", True))
            pending_stale = timers[-1]
            self.assertEqual(pending_stale.delay, 60)
            await coordinator.async_shutdown()
            pending_stale.handle.cancel.assert_called_once()

    async def _setup_entry_with_read(
        self, config_dir: str, read: AsyncMock
    ) -> AquaNotCoordinator:
        hass = HomeAssistant(config_dir)
        entry = ConfigEntry(
            domain="aquanot_fit",
            title="Synthetic pump",
            entry_id="synthetic-restart-entry",
            unique_id=_IDLE.device_id,
            data={"host": "192.168.25.67"},
            discovery_keys=MappingProxyType({}),
            options={},
            source=SOURCE_USER,
            version=1,
            minor_version=1,
            pref_disable_polling=True,
            subentries_data=None,
        )

        def forward_before_first_poll(*_args) -> None:
            read.assert_not_awaited()

        forward = AsyncMock(side_effect=forward_before_first_poll)
        hass.config_entries = SimpleNamespace(async_forward_entry_setups=forward)
        with (
            patch("custom_components.aquanot_fit.coordinator.async_get_clientsession"),
            patch("custom_components.aquanot_fit.coordinator.AquaNotClient") as client,
        ):
            client.return_value.read = read
            self.assertTrue(await async_setup_entry(hass, entry))
        await hass.async_block_till_done(wait_background_tasks=True)
        forward.assert_awaited_once_with(entry, PLATFORMS)
        read.assert_awaited_once()
        return entry.runtime_data

    async def test_restart_offline_restores_only_verified_display_values(self) -> None:
        config_dir = TemporaryDirectory()
        self.addCleanup(config_dir.cleanup)
        verified_at = datetime(2026, 4, 2, 12, 0, tzinfo=UTC)
        active = replace(_IDLE, alarms=0x0020)
        with patch(
            "custom_components.aquanot_fit.coordinator.utcnow", return_value=verified_at
        ):
            original = await self._setup_entry_with_read(
                config_dir.name, AsyncMock(return_value=active)
            )
            await original.async_shutdown()

        restart_read = AsyncMock(
            side_effect=[
                CannotConnect("synthetic private context"),
                replace(_IDLE, battery_voltage=13.81),
            ]
        )
        with (
            patch("custom_components.aquanot_fit.coordinator.utcnow") as utc,
            patch("custom_components.aquanot_fit.coordinator.monotonic") as monotonic,
        ):
            utc.return_value = verified_at + timedelta(seconds=20)
            monotonic.return_value = 120
            restarted = await self._setup_entry_with_read(config_dir.name, restart_read)
            self.addAsyncCleanup(restarted.async_shutdown)
            display = AquaNotDisplaySensor(
                restarted,
                next(
                    sensor
                    for sensor in DISPLAY_SENSORS
                    if sensor.key == "battery_voltage_display"
                ),
            )
            numeric = AquaNotSensor(
                restarted,
                next(sensor for sensor in SENSORS if sensor.key == "battery_voltage"),
            )
            alarm = AquaNotBinarySensor(
                restarted,
                next(
                    sensor for sensor in BINARY_SENSORS if sensor.key == "active_alarm"
                ),
            )
            connectivity = AquaNotConnectivitySensor(restarted)
            connection = AquaNotConnectionSensor(restarted)
            failure = AquaNotPollFailureSensor(restarted)

            self.assertIsNone(restarted.data)
            self.assertEqual(restarted.status, "offline")
            self.assertEqual(restarted.reading_age_seconds, 20)
            self.assertEqual(
                connection.extra_state_attributes["last_successful_reading"],
                verified_at.isoformat(),
            )
            self.assertTrue(display.available)
            self.assertEqual(display.native_value, "13.04 V · last known")
            self.assertFalse(numeric.available)
            self.assertFalse(alarm.available)
            self.assertTrue(connectivity.available)
            self.assertFalse(connectivity.is_on)
            self.assertTrue(failure.available)
            self.assertEqual(
                failure.native_value, "Could not read controller telemetry"
            )

            utc.return_value = verified_at + timedelta(seconds=30)
            monotonic.return_value = 130
            await restarted.async_refresh()
            self.assertEqual(restarted.status, "live")
            self.assertEqual(restarted.last_successful_reading, utc.return_value)
            self.assertEqual(display.native_value, "13.81 V")
            self.assertTrue(numeric.available)
            self.assertEqual(numeric.native_value, 13.81)
            self.assertTrue(alarm.available)
            self.assertFalse(alarm.is_on)
            self.assertTrue(connectivity.is_on)

    async def test_offline_startup_without_cache_has_no_display_value(self) -> None:
        config_dir = TemporaryDirectory()
        self.addCleanup(config_dir.cleanup)
        coordinator = await self._setup_entry_with_read(
            config_dir.name,
            AsyncMock(
                side_effect=CannotConnect("Controller timed out after one retry")
            ),
        )
        self.addAsyncCleanup(coordinator.async_shutdown)
        display = AquaNotDisplaySensor(
            coordinator,
            next(
                sensor
                for sensor in DISPLAY_SENSORS
                if sensor.key == "battery_voltage_display"
            ),
        )
        self.assertIsNone(coordinator.last_successful_reading)
        self.assertFalse(display.available)
        self.assertIsNone(display.native_value)
        self.assertFalse(AquaNotConnectivitySensor(coordinator).is_on)
