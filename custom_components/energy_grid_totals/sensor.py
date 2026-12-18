"""Sensors that mirror the Energy dashboard grid totals."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any

from homeassistant.components.energy.data import EnergyManager, async_get_manager
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfEnergy,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.unit_conversion import EnergyConverter

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class GridSensorDescription(SensorEntityDescription):
    """Describes a grid total sensor."""

    flow_key: str  # "flow_from" (consumption) or "flow_to" (return)
    energy_key: str  # key of the energy statistic inside a flow
    money_key: str  # key of the cost/compensation statistic inside a flow
    is_money: bool = False
    # Suffix of the unique_id used by core's auto-generated cost sensors
    registry_suffix: str = ""


SENSORS: tuple[GridSensorDescription, ...] = (
    GridSensorDescription(
        key="grid_consumption",
        translation_key="grid_consumption",
        name="Grid consumption total",
        icon="mdi:transmission-tower-export",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        flow_key="flow_from",
        energy_key="stat_energy_from",
        money_key="stat_cost",
    ),
    GridSensorDescription(
        key="grid_cost",
        translation_key="grid_cost",
        name="Grid consumption cost total",
        icon="mdi:cash-minus",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        flow_key="flow_from",
        energy_key="stat_energy_from",
        money_key="stat_cost",
        is_money=True,
        registry_suffix="_cost",
    ),
    GridSensorDescription(
        key="grid_return",
        translation_key="grid_return",
        name="Grid return total",
        icon="mdi:transmission-tower-import",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=2,
        flow_key="flow_to",
        energy_key="stat_energy_to",
        money_key="stat_compensation",
    ),
    GridSensorDescription(
        key="grid_compensation",
        translation_key="grid_compensation",
        name="Grid return compensation total",
        icon="mdi:cash-plus",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        flow_key="flow_to",
        energy_key="stat_energy_to",
        money_key="stat_compensation",
        is_money=True,
        registry_suffix="_compensation",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensors."""
    async_add_entities(GridTotalSensor(entry, desc) for desc in SENSORS)


class GridTotalSensor(SensorEntity):
    """Sums the grid sources configured in the Energy dashboard."""

    entity_description: GridSensorDescription
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, description: GridSensorDescription) -> None:
        """Initialize."""
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Energy Dashboard Grid",
            entry_type=DeviceEntryType.SERVICE,
        )
        self._manager: EnergyManager | None = None
        self._sources: list[str] = []
        self._unsub_states: Callable[[], None] | None = None
        self._unit: str | None = None
        self._attr_native_value: float | None = None

    # -- lifecycle -----------------------------------------------------------

    async def async_added_to_hass(self) -> None:
        """Hook up to the energy preferences and registry."""
        self._manager = await async_get_manager(self.hass)
        self.async_on_remove(self._manager.async_listen_updates(self._prefs_updated))
        self.async_on_remove(
            self.hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_updated
            )
        )
        self.async_on_remove(self._unsubscribe_states)
        self._refresh_sources()

    @callback
    def _unsubscribe_states(self) -> None:
        if self._unsub_states:
            self._unsub_states()
            self._unsub_states = None

    async def _prefs_updated(self) -> None:
        """The Energy dashboard configuration changed."""
        self._refresh_sources()
        self.async_write_ha_state()

    @callback
    def _registry_updated(self, event: Event) -> None:
        """Core's cost sensors can appear a moment after prefs are saved."""
        if event.data.get("action") == "create":
            before = list(self._sources)
            self._refresh_sources()
            if before != self._sources:
                self.async_write_ha_state()

    @callback
    def _state_changed(self, event: Event) -> None:
        self._recalculate()
        self.async_write_ha_state()

    # -- source resolution ---------------------------------------------------

    def _resolve_sources(self) -> list[str]:
        """Return the entity ids to sum, based on the Energy dashboard prefs."""
        desc = self.entity_description
        prefs: dict[str, Any] = (self._manager.data if self._manager else None) or {}
        registry = er.async_get(self.hass)
        sources: list[str] = []

        for source in prefs.get("energy_sources", []):
            if source.get("type") != "grid":
                continue
            for flow in source.get(desc.flow_key, []):
                if not desc.is_money:
                    if stat := flow.get(desc.energy_key):
                        sources.append(stat)
                    continue

                # Cost / compensation: explicit statistic if the user chose one
                if stat := flow.get(desc.money_key):
                    sources.append(stat)
                    continue

                # Otherwise (fixed price / price entity) core generates a
                # "<energy sensor>_cost" style sensor; find it in the registry.
                energy_stat = flow.get(desc.energy_key)
                if not energy_stat:
                    continue
                for reg_entry in registry.entities.values():
                    if (
                        reg_entry.platform == "energy"
                        and reg_entry.domain == "sensor"
                        and reg_entry.unique_id.startswith(energy_stat)
                        and reg_entry.unique_id.endswith(desc.registry_suffix)
                    ):
                        sources.append(reg_entry.entity_id)
                        break

        return sources

    @callback
    def _refresh_sources(self) -> None:
        new_sources = self._resolve_sources()
        if new_sources != self._sources or (
            new_sources and self._unsub_states is None
        ):
            self._unsubscribe_states()
            self._sources = new_sources
            if new_sources:
                self._unsub_states = async_track_state_change_event(
                    self.hass, new_sources, self._state_changed
                )
        self._recalculate()

    # -- value ---------------------------------------------------------------

    @callback
    def _recalculate(self) -> None:
        desc = self.entity_description

        if not self._sources:
            self._attr_native_value = None
            return

        total = 0.0
        units: set[str] = set()

        for entity_id in self._sources:
            state = self.hass.states.get(entity_id)
            if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
                # Keep the previous value rather than publishing a partial sum,
                # which would look like a meter reset.
                return
            try:
                value = float(state.state)
            except ValueError:
                return

            unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
            if desc.is_money:
                if unit:
                    units.add(unit)
            elif unit and unit != UnitOfEnergy.KILO_WATT_HOUR:
                try:
                    value = EnergyConverter.convert(
                        value, unit, UnitOfEnergy.KILO_WATT_HOUR
                    )
                except HomeAssistantError:
                    _LOGGER.warning("Cannot convert %s (%s) to kWh", entity_id, unit)
                    return
            total += value

        if desc.is_money:
            self._unit = next(iter(units)) if len(units) == 1 else self.hass.config.currency

        self._attr_native_value = round(total, 4)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit (currency for money sensors)."""
        if self.entity_description.is_money:
            return self._unit or self.hass.config.currency
        return self.entity_description.native_unit_of_measurement

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Show which entities feed this total."""
        return {"source_entities": list(self._sources)}
