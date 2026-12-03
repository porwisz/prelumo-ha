"""Manual schedule draft (slot SoC and power) and the hot water setpoints."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE, UnitOfPower, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import PrelumoConfigEntry
from .coordinator import PrelumoCoordinator
from .core import dhw
from .core.plan import MAX_POWER_W, SLOT_COUNT
from .entity import PrelumoEntity, PrelumoSlotEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: PrelumoConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    c = entry.runtime_data
    async_add_entities(
        [SlotSoc(c, n, "soc") for n in range(1, SLOT_COUNT + 1)]
        + [SlotPower(c, n, "power") for n in range(1, SLOT_COUNT + 1)]
        + [DhwSetpoint(c, name) for name in dhw.SETPOINTS]
    )


class SlotSoc(PrelumoSlotEntity, NumberEntity):
    _platform = "number"
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_mode = NumberMode.BOX

    @property
    def native_value(self) -> float:
        return self.slot.soc

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.draft_set(self._index, soc=int(round(value)))


class SlotPower(PrelumoSlotEntity, NumberEntity):
    """Slot power in kW (the inverter takes W): caps ALL battery output in the slot."""

    _platform = "number"
    _attr_native_min_value = 0
    _attr_native_max_value = MAX_POWER_W / 1000
    _attr_native_step = 0.1
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_mode = NumberMode.BOX

    @property
    def native_value(self) -> float:
        return round(self.slot.power / 1000, 1)

    async def async_set_native_value(self, value: float) -> None:
        self.coordinator.draft_set(self._index, power=int(round(value * 10)) * 100)


class DhwSetpoint(PrelumoEntity, NumberEntity, RestoreEntity):
    """A named hot water temperature (night, keep, ...) the boosts and fixed steps use."""

    _platform = "number"
    _attr_native_min_value = dhw.SETPOINT_MIN
    _attr_native_max_value = dhw.SETPOINT_MAX
    _attr_native_step = 0.5
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: PrelumoCoordinator, name: str) -> None:
        super().__init__(coordinator, f"dhw_{name}")
        self._name = name

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        try:
            value = float(last.state) if last else None
        except ValueError:
            value = None
        if value is not None and dhw.SETPOINT_MIN <= value <= dhw.SETPOINT_MAX:
            self.coordinator.dhw.setpoints[self._name] = value

    @property
    def native_value(self) -> float:
        return self.coordinator.dhw.setpoints[self._name]

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.dhw.set_setpoint(self._name, value)
        self.async_write_ha_state()
