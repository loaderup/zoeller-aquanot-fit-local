"""Telemetry sensors for the AquaNot Fit 508."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .activity import ActivityWindow, PollSuccessWindow
from .client import AquaNotReading
from .coordinator import (
    AquaNotConfigEntry,
    AquaNotCoordinator,
    AquaNotDisplayReading,
)
from .entity import AquaNotEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class AquaNotSensorDescription(SensorEntityDescription):
    """Describe a field and its published units."""

    value_fn: Callable[[AquaNotReading], float | int | None]
    attach_to_device: bool = True


@dataclass(frozen=True, kw_only=True)
class AquaNotDisplaySensorDescription(SensorEntityDescription):
    """Describe how to display one cached or live measurement."""

    value_fn: Callable[[AquaNotDisplayReading], str | None]


@dataclass(frozen=True, kw_only=True)
class AquaNotActivitySensorDescription(SensorEntityDescription):
    """Describe a derived measurement from observation history."""

    value_fn: Callable[
        [AquaNotCoordinator], ActivityWindow | PollSuccessWindow | datetime | int | None
    ]
    window_seconds: int | None = None


def _format_motor_runtime(seconds: float) -> str:
    """Show elapsed time as hours and remaining whole minutes."""
    hours, minutes = divmod(int(seconds) // 60, 60)
    return f"{hours}h {minutes:02d}m"


def _format_system_runtime(seconds: float) -> str:
    """Show elapsed time as 365-day years, days, and remaining whole minutes."""
    days, minutes = divmod(int(seconds) // 60, 24 * 60)
    years, days = divmod(days, 365)
    return f"{years}y {days}d {minutes}m"


SENSORS = (
    AquaNotSensorDescription(
        key="battery_voltage",
        translation_key="battery_voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        attach_to_device=False,
        entity_registry_visible_default=False,
        value_fn=lambda reading: reading.battery_voltage,
    ),
    AquaNotSensorDescription(
        key="charge_current",
        translation_key="charge_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        attach_to_device=False,
        entity_registry_visible_default=False,
        value_fn=lambda reading: reading.charge_current,
    ),
    AquaNotSensorDescription(
        key="motor_current",
        translation_key="motor_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        attach_to_device=False,
        entity_registry_visible_default=False,
        value_fn=lambda reading: reading.motor_current,
    ),
    AquaNotSensorDescription(
        key="motor_runtime",
        translation_key="motor_runtime",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        attach_to_device=False,
        entity_registry_visible_default=False,
        value_fn=lambda reading: reading.motor_runtime,
    ),
    AquaNotSensorDescription(
        key="system_runtime",
        translation_key="system_runtime",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        attach_to_device=False,
        entity_registry_visible_default=False,
        value_fn=lambda reading: reading.system_runtime,
    ),
    AquaNotSensorDescription(
        key="operational_float_count",
        translation_key="operational_float_count",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda reading: reading.operational_float_count,
    ),
    AquaNotSensorDescription(
        key="high_water_float_count",
        translation_key="high_water_float_count",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda reading: reading.high_water_float_count,
    ),
)


DISPLAY_SENSORS = (
    AquaNotDisplaySensorDescription(
        key="battery_voltage_display",
        translation_key="battery_voltage_display",
        value_fn=lambda reading: (
            f"{reading.battery_voltage:.2f} V"
            if reading.battery_voltage is not None
            else None
        ),
    ),
    AquaNotDisplaySensorDescription(
        key="charge_current_display",
        translation_key="charge_current_display",
        value_fn=lambda reading: f"{reading.charge_current:.1f} A",
    ),
    AquaNotDisplaySensorDescription(
        key="motor_current_display",
        translation_key="motor_current_display",
        value_fn=lambda reading: f"{reading.motor_current:.1f} A",
    ),
    AquaNotDisplaySensorDescription(
        key="motor_runtime_display",
        translation_key="motor_runtime_display",
        value_fn=lambda reading: _format_motor_runtime(reading.motor_runtime),
    ),
    AquaNotDisplaySensorDescription(
        key="system_runtime_display",
        translation_key="system_runtime_display",
        value_fn=lambda reading: _format_system_runtime(reading.system_runtime),
    ),
)


ACTIVITY_SENSORS = (
    AquaNotActivitySensorDescription(
        key="motor_runtime_last_24h",
        translation_key="motor_runtime_last_24h",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=2,
        value_fn=lambda coordinator: coordinator.motor_runtime_last_24h,
    ),
    AquaNotActivitySensorDescription(
        key="motor_runtime_last_7d",
        translation_key="motor_runtime_last_7d",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.MINUTES,
        suggested_display_precision=2,
        value_fn=lambda coordinator: coordinator.motor_runtime_last_7d,
    ),
    AquaNotActivitySensorDescription(
        key="last_motor_runtime_increase",
        translation_key="last_motor_runtime_increase",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda coordinator: coordinator.last_motor_runtime_increase,
    ),
    AquaNotActivitySensorDescription(
        key="brief_dropouts_last_24h",
        translation_key="brief_dropouts_last_24h",
        entity_category=EntityCategory.DIAGNOSTIC,
        window_seconds=24 * 60 * 60,
        value_fn=lambda coordinator: coordinator.brief_dropouts_last_24h,
    ),
    AquaNotActivitySensorDescription(
        key="poll_success_rate_last_24h",
        translation_key="poll_success_rate_last_24h",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        value_fn=lambda coordinator: coordinator.poll_success_last_24h,
    ),
    AquaNotActivitySensorDescription(
        key="last_failed_poll",
        translation_key="last_failed_poll",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda coordinator: coordinator.last_failed_poll,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AquaNotConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the controller's sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            *(AquaNotSensor(coordinator, sensor) for sensor in SENSORS),
            *(AquaNotDisplaySensor(coordinator, sensor) for sensor in DISPLAY_SENSORS),
            *(
                AquaNotActivitySensor(coordinator, sensor)
                for sensor in ACTIVITY_SENSORS
            ),
            AquaNotConnectionSensor(coordinator),
            AquaNotPollFailureSensor(coordinator),
        ]
    )


class AquaNotSensor(AquaNotEntity, SensorEntity):
    """Expose one field from the latest reading."""

    entity_description: AquaNotSensorDescription

    def __init__(
        self, coordinator: AquaNotCoordinator, description: AquaNotSensorDescription
    ) -> None:
        """Set up the sensor and its metadata."""
        super().__init__(coordinator, description.key)
        self.entity_description = description
        if not description.attach_to_device:
            self._attr_device_info = None

    @property
    def native_value(self) -> float | int | None:
        """Return the latest value in the sensor's native units."""
        reading = self.coordinator.data
        if reading is None:
            return None
        return self.entity_description.value_fn(reading)


class AquaNotDisplaySensor(AquaNotEntity, SensorEntity):
    """Keep the latest measurement visible when the controller stops responding."""

    entity_description: AquaNotDisplaySensorDescription

    def __init__(
        self,
        coordinator: AquaNotCoordinator,
        description: AquaNotDisplaySensorDescription,
    ) -> None:
        """Set up a device display that can use a restored reading."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """Show the display once a reading has been received."""
        return self.coordinator.display_reading is not None

    @property
    def native_value(self) -> str | None:
        """Label a measurement from the most recent successful read as needed."""
        reading = self.coordinator.display_reading
        if reading is None:
            return None
        value = self.entity_description.value_fn(reading)
        if value is None:
            return None
        suffix = "" if self.coordinator.status == "live" else " · last known"
        return f"{value}{suffix}"


class AquaNotActivitySensor(AquaNotEntity, SensorEntity):
    """Expose observations without depending on the most recent poll's result."""

    _unrecorded_attributes = frozenset(
        {
            "coverage_seconds",
            "coverage_start",
            "successful_polls",
            "failed_polls",
            "observed_since",
        }
    )
    entity_description: AquaNotActivitySensorDescription

    def __init__(
        self,
        coordinator: AquaNotCoordinator,
        description: AquaNotActivitySensorDescription,
    ) -> None:
        """Set up the observed activity or connection metric."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        """Retain observation history through a network outage."""
        return True

    @property
    def native_value(self) -> datetime | float | int | None:
        """Return a rolling rate, total, count, or observation timestamp."""
        value = self.entity_description.value_fn(self.coordinator)
        if isinstance(value, PollSuccessWindow):
            return value.rate
        return value.seconds if isinstance(value, ActivityWindow) else value

    @property
    def extra_state_attributes(
        self,
    ) -> dict[str, float | int | bool | str | None] | None:
        """Describe the requested window and how much was observed."""
        if (window_seconds := self.entity_description.window_seconds) is not None:
            return {"window_seconds": window_seconds}
        value = self.entity_description.value_fn(self.coordinator)
        if isinstance(value, PollSuccessWindow):
            return {
                "successful_polls": value.successful_polls,
                "failed_polls": value.failed_polls,
                "window_seconds": value.window_seconds,
                "observed_since": (
                    value.observed_since.isoformat()
                    if value.observed_since is not None
                    else None
                ),
            }
        if isinstance(value, ActivityWindow):
            return {
                "observed_runtime_seconds": value.seconds,
                "window_seconds": value.window_seconds,
                "coverage_seconds": value.coverage_seconds,
                "full_window_covered": value.complete,
                "coverage_start": (
                    value.coverage_start.isoformat()
                    if value.coverage_start is not None
                    else None
                ),
            }
        return None


class AquaNotConnectionSensor(AquaNotEntity, SensorEntity):
    """Show how recently Home Assistant read the controller."""

    entity_description = SensorEntityDescription(
        key="connection_status", translation_key="connection_status"
    )

    def __init__(self, coordinator: AquaNotCoordinator) -> None:
        """Set up the connection status sensor."""
        super().__init__(coordinator, self.entity_description.key)

    @property
    def available(self) -> bool:
        """Show the connection status even when a refresh fails."""
        return True

    @property
    def native_value(self) -> str:
        """Describe the connection and the age of the last reading."""
        status = self.coordinator.status
        label = status.capitalize()
        age = self.coordinator.reading_age_seconds
        if status == "live" or age is None:
            return label
        elapsed = f"{age}s" if age < 60 else f"{age // 60}m"
        return f"{label} · last read {elapsed} ago"

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Expose the absolute time of the most recent successful refresh."""
        last_reading = self.coordinator.last_successful_reading
        return {
            "last_successful_reading": (
                last_reading.isoformat() if last_reading is not None else None
            )
        }


class AquaNotPollFailureSensor(AquaNotEntity, SensorEntity):
    """Show why the last unsuccessful poll failed."""

    entity_description = SensorEntityDescription(
        key="last_poll_failure",
        translation_key="last_poll_failure",
        entity_category=EntityCategory.DIAGNOSTIC,
    )

    def __init__(self, coordinator: AquaNotCoordinator) -> None:
        """Set up the poll-failure diagnostic."""
        super().__init__(coordinator, self.entity_description.key)

    @property
    def available(self) -> bool:
        """Show the diagnostic even when a refresh fails."""
        return True

    @property
    def native_value(self) -> str:
        """Return the last known failure reason, if any."""
        return self.coordinator.last_failure_reason or "None recorded"
