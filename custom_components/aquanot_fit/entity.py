"""Base entity for one AquaNot Fit 508 controller."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL
from .coordinator import AquaNotCoordinator


class AquaNotEntity(CoordinatorEntity[AquaNotCoordinator]):
    """Give all entities from a controller one stable device identity."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AquaNotCoordinator, key: str) -> None:
        """Associate this entity with a device without identifying it by IP."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.device_id}_{key}"
        reading = coordinator.data
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.device_id)},
            manufacturer=MANUFACTURER,
            model=MODEL,
            name=MODEL,
            **({"sw_version": reading.firmware} if reading is not None else {}),
        )

    @property
    def available(self) -> bool:
        """Keep the latest verified state available through short dropouts."""
        return self.coordinator.telemetry_available
