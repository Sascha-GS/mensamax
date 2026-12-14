"""Binary sensors of the MensaMax integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import CONF_LOW_BALANCE, DEFAULT_LOW_BALANCE
from .coordinator import MensaMaxConfigEntry, MensaMaxCoordinator
from .entity import MensaMaxEntity

PARALLEL_UPDATES = 0


def _low_balance(coordinator: MensaMaxCoordinator) -> bool | None:
    balance = coordinator.data.balance
    value = (
        balance.including_orders
        if balance.including_orders is not None
        else balance.current
    )
    if value is None:
        return None
    threshold = coordinator.config_entry.options.get(
        CONF_LOW_BALANCE, DEFAULT_LOW_BALANCE
    )
    return value < threshold


@dataclass(frozen=True, kw_only=True)
class MensaMaxBinarySensorDescription(BinarySensorEntityDescription):
    """Describe a MensaMax binary sensor."""

    value_fn: Callable[[MensaMaxCoordinator], bool | None]


BINARY_SENSORS: tuple[MensaMaxBinarySensorDescription, ...] = (
    MensaMaxBinarySensorDescription(
        key="ordered_today",
        translation_key="ordered_today",
        value_fn=lambda c: c.ordered_meal(dt_util.now().date()) is not None,
    ),
    MensaMaxBinarySensorDescription(
        key="picked_up_today",
        translation_key="picked_up_today",
        value_fn=lambda c: bool(
            (meal := c.ordered_meal(dt_util.now().date())) and meal.picked_up
        ),
    ),
    MensaMaxBinarySensorDescription(
        key="low_balance",
        translation_key="low_balance",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=_low_balance,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MensaMaxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        MensaMaxBinarySensor(coordinator, description) for description in BINARY_SENSORS
    )


class MensaMaxBinarySensor(MensaMaxEntity, BinarySensorEntity):
    """A MensaMax binary sensor."""

    entity_description: MensaMaxBinarySensorDescription

    @property
    def is_on(self) -> bool | None:
        """Return the state."""
        return self.entity_description.value_fn(self.coordinator)
