"""Fan mode and blowing style (settings used by the next fan command)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import S1ConfigEntry
from .entity import S1Entity
from .hub import S1Hub
from .protocol import FanMode, FanStrength

_MODES = {"timer": FanMode.TIMER, "temperature": FanMode.TEMPERATURE}
_STYLES = {"continuous": FanStrength.CONTINUOUS, "breathing": FanStrength.BREATHING}


async def async_setup_entry(
    hass: HomeAssistant, entry: S1ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    hub = entry.runtime_data
    if hub.has_ble:
        async_add_entities([S1FanModeSelect(hub), S1FanStyleSelect(hub)])


class S1FanModeSelect(S1Entity, SelectEntity, RestoreEntity):
    """Timer or temperature mode. Changing it while the fan runs applies it at once."""

    _attr_translation_key = "fan_mode"
    _attr_options = list(_MODES)

    def __init__(self, hub: S1Hub) -> None:
        super().__init__(hub, "fan_mode")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in _MODES:
            self._hub.fan_run_mode = _MODES[last.state]

    @property
    def current_option(self) -> str:
        return "temperature" if self._hub.fan_run_mode is FanMode.TEMPERATURE else "timer"

    async def async_select_option(self, option: str) -> None:
        self._hub.fan_run_mode = _MODES[option]
        self.async_write_ha_state()
        await self._hub.async_fan_settings_changed()


class S1FanStyleSelect(S1Entity, SelectEntity, RestoreEntity):
    """Continuous or breathing (timer mode)."""

    _attr_translation_key = "fan_style"
    _attr_options = list(_STYLES)

    def __init__(self, hub: S1Hub) -> None:
        super().__init__(hub, "fan_style")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in _STYLES:
            self._hub.fan_strength = _STYLES[last.state]

    @property
    def current_option(self) -> str:
        return "breathing" if self._hub.fan_strength is FanStrength.BREATHING else "continuous"

    async def async_select_option(self, option: str) -> None:
        self._hub.fan_strength = _STYLES[option]
        self.async_write_ha_state()
        await self._hub.async_fan_settings_changed()
