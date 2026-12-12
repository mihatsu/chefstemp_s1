"""Fan duration and target temperature (settings used by the next fan command)."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import S1ConfigEntry
from .const import UNIT_F
from .entity import S1Entity
from .hub import S1Hub
from .protocol import FAN_MAX_SECONDS, FAN_MAX_TARGET_C, FAN_MIN_SECONDS, FAN_MIN_TARGET_C

# The range offered in the UI: what a grill fan is actually used for.
_UI_MIN_C, _UI_MAX_C = 100, 350

# The duration slider is shown in minutes; the wire format is seconds.
_MIN_SECONDS_PER_MINUTE = 60


def _c_to_f(c: float) -> float:
    return c * 9 / 5 + 32


def _f_to_c(f: float) -> float:
    return (f - 32) * 5 / 9


async def async_setup_entry(
    hass: HomeAssistant, entry: S1ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    hub = entry.runtime_data
    if hub.has_ble:
        async_add_entities([S1FanDuration(hub), S1FanTarget(hub)])


class S1FanDuration(S1Entity, NumberEntity, RestoreEntity):
    """How long the fan blows in timer mode."""

    _attr_translation_key = "fan_duration"
    _attr_device_class = NumberDeviceClass.DURATION
    # Shown in minutes (the useful range of a fan timer); converted to the
    # seconds the device expects. FAN_MIN/MAX_SECONDS still bound the wire value.
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value = FAN_MIN_SECONDS / _MIN_SECONDS_PER_MINUTE
    _attr_native_max_value = round(FAN_MAX_SECONDS / _MIN_SECONDS_PER_MINUTE)
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, hub: S1Hub) -> None:
        super().__init__(hub, "fan_duration")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None:
            try:
                # States restored from before the minutes switch may hold seconds;
                # clamping to the wire range keeps both readings safe.
                seconds = float(last.state) * _MIN_SECONDS_PER_MINUTE
                self._hub.fan_seconds = min(FAN_MAX_SECONDS, max(FAN_MIN_SECONDS, int(seconds)))
            except ValueError:
                pass

    @property
    def native_value(self) -> float:
        return round(self._hub.fan_seconds / _MIN_SECONDS_PER_MINUTE)

    async def async_set_native_value(self, value: float) -> None:
        seconds = value * _MIN_SECONDS_PER_MINUTE
        self._hub.fan_seconds = min(FAN_MAX_SECONDS, max(FAN_MIN_SECONDS, int(seconds)))
        self.async_write_ha_state()
        await self._hub.async_fan_settings_changed()


class S1FanTarget(S1Entity, NumberEntity, RestoreEntity):
    """The temperature the fan holds in temperature mode (in the unit chosen at setup)."""

    _attr_translation_key = "fan_target_temperature"
    # No temperature device class on purpose: that would make Home Assistant convert the
    # value to its own unit system and ignore the unit chosen at setup.
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, hub: S1Hub) -> None:
        super().__init__(hub, "fan_target_temperature")
        self._fahrenheit = hub.unit == UNIT_F
        if self._fahrenheit:
            self._attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
            self._attr_native_min_value = round(_c_to_f(_UI_MIN_C))
            self._attr_native_max_value = round(_c_to_f(_UI_MAX_C))
        else:
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
            self._attr_native_min_value = _UI_MIN_C
            self._attr_native_max_value = _UI_MAX_C

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None:
            try:
                restored = float(last.state)
            except ValueError:
                return
            celsius = _f_to_c(restored) if self._fahrenheit else restored
            self._hub.fan_target_c = min(FAN_MAX_TARGET_C, max(FAN_MIN_TARGET_C, round(celsius)))

    @property
    def native_value(self) -> float:
        c = self._hub.fan_target_c
        return round(_c_to_f(c)) if self._fahrenheit else c

    async def async_set_native_value(self, value: float) -> None:
        celsius = _f_to_c(value) if self._fahrenheit else value
        self._hub.fan_target_c = min(FAN_MAX_TARGET_C, max(FAN_MIN_TARGET_C, round(celsius)))
        self.async_write_ha_state()
        await self._hub.async_fan_settings_changed()
