# Energy Dashboard Grid Totals

A Home Assistant custom integration that reads the **grid** configuration from
the Energy dashboard and exposes the totals as normal sensors you can place on
any dashboard, use in automations, or graph.

## Entities

| Entity | Meaning | Device class / state class |
|---|---|---|
| `sensor.energy_dashboard_grid_grid_consumption_total` | Sum of all "Grid consumption" sources (kWh) | energy / total_increasing |
| `sensor.energy_dashboard_grid_grid_consumption_cost_total` | Sum of the matching costs | monetary / total |
| `sensor.energy_dashboard_grid_grid_return_total` | Sum of all "Return to grid" sources (kWh) | energy / total_increasing |
| `sensor.energy_dashboard_grid_grid_return_compensation_total` | Sum of the matching compensation | monetary / total |

(Exact entity IDs depend on your naming; check Settings → Devices & services.)

They follow the Energy dashboard live: add, remove or change a grid source and
the sensors re-resolve automatically. Multiple grid sources are summed.
Cost works whether you picked a cost entity, a price entity or a fixed price
(for the latter two, Home Assistant's own generated `*_cost` sensor is used).

## Install

1. Copy `custom_components/energy_grid_totals` into your HA `config/custom_components/` folder
   (or add this repo to HACS as a custom repository).
2. Restart Home Assistant.
3. Settings → Devices & services → Add integration → **Energy Dashboard Grid Totals**.

The grid must already be configured under Settings → Dashboards → Energy.

## Dashboard example

```yaml
type: entities
title: Grid
entities:
  - entity: sensor.energy_dashboard_grid_grid_consumption_total
  - entity: sensor.energy_dashboard_grid_grid_consumption_cost_total
```

Per-day/month figures: use the `statistic` card or a `utility_meter` on top of these sensors:

```yaml
type: statistic
entity: sensor.energy_dashboard_grid_grid_consumption_cost_total
stat_type: change
period:
  calendar:
    period: month
```

## Notes and limitations

- These are lifetime totals (as the underlying meters are), not "today" values.
- If any source is temporarily unavailable, the sensor keeps its last value instead
  of publishing a partial sum (which would look like a meter reset).
- Sources that are *external statistics* (imported, not backed by an entity, e.g. `domain:name`)
  have no live state and are not supported.
- Cost units are taken from the source sensors, falling back to your HA currency.
