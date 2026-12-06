"""Pump state and alarms from the AquaNot Fit 508."""

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .client import AquaNotReading
from .const import (
    ALARM_AC_POWER_MISSING,
    ALARM_BATTERY_FAULTS,
    ALARM_FLOAT_FAULTS,
    ALARM_HIGH_WATER,
    ALARM_LOW_BATTERY,
    ALARM_PROBLEMS,
    ALARM_PUMP_FAULTS,
)
from .coordinator import AquaNotConfigEntry, AquaNotCoordinator
from .entity import AquaNotEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class AquaNotBinarySensorDescription(BinarySensorEntityDescription):
    """Describe how to interpret one binary state."""

    is_on_fn: Callable[[AquaNotReading], bool]


BINARY_SENSORS = (
    AquaNotBinarySensorDescription(
        key="pump_running",
        translation_key="pump_running",
        device_class=BinarySensorDeviceClass.RUNNING,
        is_on_fn=lambda reading: reading.pump_running,
    ),
    AquaNotBinarySensorDescription(
        key="charging",
        translation_key="charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        is_on_fn=lambda reading: reading.charger_active,
    ),
    AquaNotBinarySensorDescription(
        key="high_water",
        translation_key="high_water",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda reading: bool(reading.alarms & ALARM_HIGH_WATER),
    ),
    AquaNotBinarySensorDescription(
        key="ac_power_missing",
        translation_key="ac_power_missing",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda reading: (
            reading.primary_power_missing
            or bool(reading.alarms & ALARM_AC_POWER_MISSING)
        ),
    ),
    AquaNotBinarySensorDescription(
        key="low_battery",
        translation_key="low_battery",
        device_class=BinarySensorDeviceClass.BATTERY,
        is_on_fn=lambda reading: bool(reading.alarms & ALARM_LOW_BATTERY),
    ),
    AquaNotBinarySensorDescription(
        key="bad_battery",
        translation_key="bad_battery",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda reading: bool(reading.alarms & ALARM_BATTERY_FAULTS),
    ),
    AquaNotBinarySensorDescription(
        key="pump_fault",
        translation_key="pump_fault",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda reading: bool(reading.alarms & ALARM_PUMP_FAULTS),
    ),
    AquaNotBinarySensorDescription(
        key="float_fault",
        translation_key="float_fault",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda reading: bool(reading.alarms & ALARM_FLOAT_FAULTS),
    ),
    AquaNotBinarySensorDescription(
        key="active_alarm",
        translation_key="active_alarm",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda reading: bool(reading.alarms & ALARM_PROBLEMS),
    ),
    AquaNotBinarySensorDescription(
        key="latched_alarm",
        translation_key="latched_alarm",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        is_on_fn=lambda reading: bool(reading.latched_alarms & ALARM_PROBLEMS),
    ),
    AquaNotBinarySensorDescription(
        key="operational_float_open",
        translation_key="operational_float_open",
        device_class=BinarySensorDeviceClass.OPENING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        is_on_fn=lambda reading: not reading.operational_float_closed,
    ),
    AquaNotBinarySensorDescription(
        key="high_water_float_open",
        translation_key="high_water_float_open",
        device_class=BinarySensorDeviceClass.OPENING,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        is_on_fn=lambda reading: not reading.high_water_float_closed,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AquaNotConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the controller's pump state and alarm sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            *(AquaNotBinarySensor(coordinator, sensor) for sensor in BINARY_SENSORS),
            AquaNotConnectivitySensor(coordinator),
        ]
    )


class AquaNotBinarySensor(AquaNotEntity, BinarySensorEntity):
    """Expose a binary state from the latest controller reading."""

    entity_description: AquaNotBinarySensorDescription

    def __init__(
        self,
        coordinator: AquaNotCoordinator,
        description: AquaNotBinarySensorDescription,
    ) -> None:
        """Set up the binary sensor and its metadata."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        """Return whether the controller reports this state or alarm."""
        reading = self.coordinator.data
        if reading is None:
            return None
        return self.entity_description.is_on_fn(reading)


class AquaNotConnectivitySensor(AquaNotEntity, BinarySensorEntity):
    """Expose online or offline status for Home Assistant automations."""

    entity_description = BinarySensorEntityDescription(
        key="connectivity",
        translation_key="connectivity",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
    )

    def __init__(self, coordinator: AquaNotCoordinator) -> None:
        """Set up the connectivity sensor."""
        super().__init__(coordinator, self.entity_description.key)

    @property
    def available(self) -> bool:
        """Keep connectivity available when the controller is offline."""
        return True

    @property
    def is_on(self) -> bool:
        """Remain connected during the brief stale-reading grace period."""
        return self.coordinator.status in ("live", "stale")
