"""Temperature sensors."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import S1ConfigEntry
from .const import UNIT_F
from .entity import S1Entity
from .hub import S1Hub
from .protocol import Kind


@dataclass(frozen=True, kw_only=True)
class S1SensorDescription(SensorEntityDescription):
    """A temperature sensor fed by one kind of measurement."""

    kind: Kind


_PROBE_KINDS = (Kind.SENSOR_1, Kind.SENSOR_2, Kind.SENSOR_3, Kind.SENSOR_4)


def _description(key: str, kind: Kind) -> S1SensorDescription:
    return S1SensorDescription(
        key=key,
        translation_key=key,
        kind=kind,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    )


# The "grill" key is the base's own (ambient) probe. Sensor 1 is verified on a real
# device; sensors 2-4 are experimental (their message codes are a guess, see protocol.py).
SENSORS: tuple[S1SensorDescription, ...] = (
    _description("grill", Kind.GRILL),
    *(_description(kind.value, kind) for kind in _PROBE_KINDS),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: S1ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Create the sensors."""
    hub = entry.runtime_data
    async_add_entities(S1Sensor(hub, description) for description in SENSORS)


class S1Sensor(S1Entity, SensorEntity):
    """Unavailable while the S1 is off or the probe is unplugged."""

    entity_description: S1SensorDescription

    def __init__(self, hub: S1Hub, description: S1SensorDescription) -> None:
        super().__init__(hub, description.key)
        self.entity_description = description
        # The unit chosen at setup is the default display unit (changeable per entity).
        self._attr_suggested_unit_of_measurement = (
            UnitOfTemperature.FAHRENHEIT if hub.unit == UNIT_F else UnitOfTemperature.CELSIUS
        )

    @property
    def available(self) -> bool:
        return self._hub.is_fresh(self.entity_description.kind)

    @property
    def native_value(self) -> float | None:
        return self._hub.value(self.entity_description.kind)
