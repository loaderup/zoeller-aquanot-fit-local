"""Fetch one telemetry response for all entities on a controller."""

import logging
import re
from asyncio import TimerHandle
from dataclasses import asdict, dataclass
from datetime import datetime
from time import monotonic
from typing import TypedDict

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.dt import parse_datetime, utcnow

from .activity import (
    DAY_SECONDS,
    WEEK_SECONDS,
    ActivityHistory,
    ActivityWindow,
    PollSuccessWindow,
    activity_cache_store,
)
from .client import AquaNotClient, AquaNotReading, CannotConnect, InvalidResponse
from .const import DOMAIN, OFFLINE_AFTER_SECONDS, POLL_INTERVAL, STALE_AFTER_SECONDS

_LOGGER = logging.getLogger(__name__)
_CACHE_SAVE_DELAY = 30
_ACTIVITY_SAVE_DELAY = 300
_CONNECTION_ERRORS = {
    "Controller timed out after one retry",
    "Controller connection failed after one retry",
}
_HTTP_ERROR = re.compile(r"Controller returned HTTP [1-5][0-9]{2}")
_FAILURE_CLASSIFICATIONS = {
    "Controller timed out after one retry": "timeout",
    "Controller connection failed after one retry": "connection",
    "Could not read controller telemetry": "connection",
    "Controller returned invalid pump telemetry": "invalid_telemetry",
    "The configured address returned a different device": "wrong_controller",
}


@dataclass(frozen=True, slots=True)
class AquaNotDisplayReading:
    """The verified measurements allowed to persist between sessions."""

    battery_voltage: float | None
    charge_current: float
    motor_current: float
    motor_runtime: float
    system_runtime: float


class _DisplayCache(TypedDict):
    device_id: str
    observed_at: str
    reading: dict[str, float | None]


def display_cache_store(hass: HomeAssistant, entry_id: str) -> Store[_DisplayCache]:
    """Open the private display cache for one config entry."""
    return Store(
        hass, 1, f"{DOMAIN}.{entry_id}.display_cache", private=True, atomic_writes=True
    )


def _valid_measurement(value: object) -> bool:
    """Check the bounds of measurements derived from controller integers."""
    return type(value) in (int, float) and 0 <= value <= 0xFFFFFFFF


def _restore_display_reading(raw: object) -> AquaNotDisplayReading | None:
    """Allow only complete, valid display values from the cached record."""
    if not isinstance(raw, dict):
        return None
    try:
        reading = AquaNotDisplayReading(**raw)
    except TypeError:
        return None
    if reading.battery_voltage is not None and not _valid_measurement(
        reading.battery_voltage
    ):
        return None
    if not all(
        _valid_measurement(value)
        for value in (
            reading.charge_current,
            reading.motor_current,
            reading.motor_runtime,
            reading.system_runtime,
        )
    ):
        return None
    return reading


class AquaNotCoordinator(DataUpdateCoordinator[AquaNotReading]):
    """Keep pump entity states in sync with a single read."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, device_id: str) -> None:
        """Set up polling and pin the telemetry to the configured device."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=POLL_INTERVAL,
            always_update=True,
        )
        self.device_id = device_id
        self.display_reading: AquaNotDisplayReading | None = None
        self.last_successful_reading: datetime | None = None
        self.last_failure_reason: str | None = None
        self.last_failure_classification: str | None = None
        self.last_update_success = False
        self._last_reading_monotonic: float | None = None
        self._reading_expiry: TimerHandle | None = None
        self._previous_update_success = self.last_update_success
        self._entry_id = entry.entry_id
        self._store = display_cache_store(hass, self._entry_id)
        self._cache_save_pending = False
        self._activity = ActivityHistory()
        self._activity_store = activity_cache_store(hass, self._entry_id)
        self._activity_save_pending = False
        self._activity_changed = False
        self._stopping = False
        self._registered_firmware: str | None = None
        self._client = AquaNotClient(
            async_get_clientsession(hass), entry.data[CONF_HOST]
        )

    async def async_load_cache(self) -> None:
        """Load display measurements and activity while leaving telemetry offline."""
        await self._async_load_display_cache()
        try:
            stored = await self._activity_store.async_load()
        except (
            HomeAssistantError,
            KeyError,
            NotImplementedError,
            TypeError,
            ValueError,
        ):
            _LOGGER.warning("Could not load stored pump activity")
            return
        self._activity.restore(stored, self.device_id, utcnow())

    async def _async_load_display_cache(self) -> None:
        """Load display measurements without restoring live telemetry."""
        try:
            stored = await self._store.async_load()
        except (
            HomeAssistantError,
            KeyError,
            NotImplementedError,
            TypeError,
            ValueError,
        ):
            _LOGGER.warning("Could not load stored pump readings")
            return

        if not isinstance(stored, dict) or stored.get("device_id") != self.device_id:
            return
        timestamp = stored.get("observed_at")
        if not isinstance(timestamp, str):
            return
        try:
            observed_at = parse_datetime(timestamp)
        except (ValueError, OverflowError):
            return
        if observed_at is None or observed_at.tzinfo is None:
            return
        age = (utcnow() - observed_at).total_seconds()
        reading = _restore_display_reading(stored.get("reading"))
        if age < 0 or reading is None:
            return
        self.display_reading = reading
        self.last_successful_reading = observed_at
        self._last_reading_monotonic = monotonic() - age

    async def async_shutdown(self) -> None:
        """Stop polling and flush the latest verified reading on unload."""
        self._stopping = True
        if self._reading_expiry is not None:
            self._reading_expiry.cancel()
            self._reading_expiry = None
        await super().async_shutdown()
        if self.data is not None:
            await self._store.async_save(self._dump_cache())
        if self._activity_changed:
            await self._activity_store.async_save(self._dump_activity())

    @callback
    def _dump_cache(self) -> _DisplayCache:
        """Serialize only display values and the verified reading timestamp."""
        assert self.display_reading is not None
        assert self.last_successful_reading is not None
        self._cache_save_pending = False
        return {
            "device_id": self.device_id,
            "observed_at": self.last_successful_reading.isoformat(),
            "reading": asdict(self.display_reading),
        }

    @callback
    def _dump_activity(self):
        """Serialize the current bounded activity after coalescing updates."""
        self._activity_save_pending = False
        return self._activity.dump(self.device_id)

    @callback
    def _update_registered_firmware(self, firmware: str) -> None:
        """Publish verified firmware when a device started without telemetry."""
        if self._registered_firmware == firmware:
            return
        if (registry := self.hass.data.get(dr.DATA_REGISTRY)) is None:
            return
        device = next(
            (
                device
                for device in dr.async_entries_for_config_entry(
                    registry, self._entry_id
                )
                if (DOMAIN, self.device_id) in device.identifiers
            ),
            None,
        )
        if device is None:
            return
        if device.sw_version != firmware:
            registry.async_update_device(device.id, sw_version=firmware)
        self._registered_firmware = firmware

    @property
    def reading_age_seconds(self) -> int | None:
        """Return seconds since the last reading passed the identity check."""
        if self._last_reading_monotonic is None:
            return None
        return int(monotonic() - self._last_reading_monotonic)

    @property
    def telemetry_available(self) -> bool:
        """Return whether a reading from this session is still within the grace period."""
        return self.status != "offline"

    @callback
    def _async_check_reading_age(self, threshold: int) -> None:
        """Schedule and publish age-based status changes without waiting for a poll."""
        assert self._last_reading_monotonic is not None
        if self._reading_expiry is not None:
            self._reading_expiry.cancel()
            self._reading_expiry = None
        age = monotonic() - self._last_reading_monotonic
        if age >= threshold:
            self.async_update_listeners()
            threshold = OFFLINE_AFTER_SECONDS
        if age < threshold:
            self._reading_expiry = self.hass.loop.call_later(
                threshold - age, self._async_check_reading_age, threshold
            )

    @property
    def motor_runtime_last_24h(self) -> ActivityWindow:
        """Return observed cumulative motor runtime gains in the last day."""
        return self._activity.runtime_window(utcnow(), DAY_SECONDS)

    @property
    def motor_runtime_last_7d(self) -> ActivityWindow:
        """Return observed cumulative motor runtime gains in the last week."""
        return self._activity.runtime_window(utcnow(), WEEK_SECONDS)

    @property
    def last_motor_runtime_increase(self) -> datetime | None:
        """Return when HA last observed an increase in the motor counter."""
        return self._activity.last_motor_runtime_increase

    @property
    def brief_dropouts_last_24h(self) -> int | None:
        """Return the number of brief recovered communication gaps."""
        return self._activity.brief_dropouts_24h(utcnow())

    @property
    def poll_success_last_24h(self) -> PollSuccessWindow:
        """Return actual completed poll outcomes recorded in the last day."""
        return self._activity.poll_success_24h(utcnow())

    @property
    def last_failed_poll(self) -> datetime | None:
        """Return the most recent failed verified telemetry poll time."""
        return self._activity.last_failed_poll

    @property
    def poll_diagnostics(self) -> dict[str, int]:
        """Return only numeric poll counters from the current session."""
        return self._activity.poll_diagnostics

    @property
    def status(self) -> str:
        """Describe whether verified telemetry is current, stale, or offline."""
        age = self.reading_age_seconds
        if self.data is None or age is None or age >= OFFLINE_AFTER_SECONDS:
            return "offline"
        return "stale" if age >= STALE_AFTER_SECONDS else "live"

    @callback
    def _async_refresh_finished(self) -> None:
        """Record one poll and notify listeners on consecutive failures."""
        if self._stopping:
            return
        previous_success = self._previous_update_success
        self._previous_update_success = self.last_update_success
        if self.last_update_success:
            assert self.last_successful_reading is not None
            assert self._last_reading_monotonic is not None
            self._activity.record_success(
                self.last_successful_reading,
                self._last_reading_monotonic,
                self.data.motor_runtime,
            )
            self._async_check_reading_age(STALE_AFTER_SECONDS)
        else:
            error = self.last_exception
            reason = str(error) if isinstance(error, UpdateFailed) else ""
            if _HTTP_ERROR.fullmatch(reason):
                self.last_failure_classification = "http"
            else:
                self.last_failure_classification = _FAILURE_CLASSIFICATIONS.get(
                    reason, "unexpected"
                )
            self.last_failure_reason = (
                reason
                if reason and (self.last_failure_classification != "unexpected")
                else "Unexpected error reading controller telemetry"
            )
            self._activity.record_failure(utcnow(), monotonic())
        self._activity_changed = True
        if not self._activity_save_pending:
            self._activity_save_pending = True
            self._activity_store.async_delay_save(
                self._dump_activity, _ACTIVITY_SAVE_DELAY
            )
        # Core skips the normal listener notification on consecutive failures.
        if not self.last_update_success and not previous_success:
            self.async_update_listeners()

    async def _async_update_data(self) -> AquaNotReading:
        """Return a complete reading from the configured pump."""
        try:
            reading = await self._client.read()
        except CannotConnect as err:
            reason = str(err)
            if reason not in _CONNECTION_ERRORS and not _HTTP_ERROR.fullmatch(reason):
                reason = "Could not read controller telemetry"
            raise UpdateFailed(reason) from None
        except InvalidResponse:
            raise UpdateFailed("Controller returned invalid pump telemetry") from None

        if reading.device_id != self.device_id:
            raise UpdateFailed("The configured address returned a different device")

        if not self._stopping:
            self.display_reading = AquaNotDisplayReading(
                battery_voltage=reading.battery_voltage,
                charge_current=reading.charge_current,
                motor_current=reading.motor_current,
                motor_runtime=reading.motor_runtime,
                system_runtime=reading.system_runtime,
            )
            self.last_successful_reading = utcnow()
            self._last_reading_monotonic = monotonic()
            self._update_registered_firmware(reading.firmware)
            if not self._cache_save_pending:
                self._cache_save_pending = True
                self._store.async_delay_save(self._dump_cache, _CACHE_SAVE_DELAY)
        return reading


AquaNotConfigEntry = ConfigEntry[AquaNotCoordinator]
