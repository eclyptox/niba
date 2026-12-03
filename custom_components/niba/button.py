"""Button to refresh Niba on demand."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import NibaCoordinator
from .sensor import device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the refresh button."""

    async_add_entities([NibaRefreshButton(entry.runtime_data, entry)])


class NibaRefreshButton(CoordinatorEntity[NibaCoordinator], ButtonEntity):
    """Ask Niba for everything now, bills and daily readings included.

    The regular cycle only asks for bills every few hours; this is for the
    day a bill is expected and waiting is not an option.
    """

    _attr_has_entity_name = True
    _attr_name = "Actualizar ahora"
    _attr_icon = "mdi:cloud-refresh-variant"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: NibaCoordinator, entry: ConfigEntry) -> None:
        """Bind the button to the entry's coordinator and device."""

        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_refresh"
        self._attr_device_info = device_info(entry)

    @property
    def available(self) -> bool:
        """Stay pressable even when the last refresh failed."""

        return True

    async def async_press(self) -> None:
        """Refresh everything right away."""

        await self.coordinator.async_refresh_everything()
