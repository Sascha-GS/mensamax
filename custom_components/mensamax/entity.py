"""Base entity of the MensaMax integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_PROJECT, DOMAIN
from .coordinator import MensaMaxCoordinator


class MensaMaxEntity(CoordinatorEntity[MensaMaxCoordinator]):
    """An entity of one MensaMax account."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: MensaMaxCoordinator, description: EntityDescription
    ) -> None:
        """Initialise the entity."""
        super().__init__(coordinator)
        self.entity_description = description
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.unique_id}_{description.key}"
        name = coordinator.data.account.first_name if coordinator.data else None
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
            name=f"MensaMax {name or entry.title}",
            manufacturer="ParentPay Deutschland (MensaMax)",
            model=entry.data[CONF_PROJECT],
            entry_type=DeviceEntryType.SERVICE,
        )
