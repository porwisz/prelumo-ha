"""Constants for Prelumo."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "prelumo"
TAGLINE: Final = "Prelumo — one step ahead of the sun"

PLATFORMS: Final = ["sensor", "binary_sensor", "select", "switch", "time", "number", "button"]

UPDATE_INTERVAL: Final = timedelta(seconds=30)
PLAN_MINUTES: Final = tuple(range(3, 60, 5))  # re-plan every 5 min, first at HH:03
# The 6 slots are a 24 h clock face the inverter repeats every day, so they are built from and
# judged on the next 24 h: every hour a slot will run in is planned. A shorter window left the
# hours past its end unplanned, and each re-plan found a "broken" hour entering at the edge.
SLOT_WINDOW_H: Final = 24
STORAGE_VERSION: Final = 1

# --- config (setup) ---------------------------------------------------
CONF_INVERTER_PREFIX: Final = "inverter_prefix"
CONF_WRITE_ACTION: Final = "write_action"
CONF_MODE_SELECT: Final = "mode_select"
CONF_MODE_EXPORT_FIRST: Final = "mode_export_first"
CONF_MODE_ZERO_EXPORT: Final = "mode_zero_export"
CONF_RCE_TODAY: Final = "rce_today"
CONF_RCE_TOMORROW: Final = "rce_tomorrow"
CONF_SOLCAST_TODAY: Final = "solcast_today"
CONF_SOLCAST_TOMORROW: Final = "solcast_tomorrow"
CONF_WEATHER: Final = "weather"
CONF_HP_POWER: Final = "heat_pump_power"
CONF_EV_SOC: Final = "ev_soc"
CONF_EV_LIMIT: Final = "ev_limit"
CONF_EV_PLUGGED: Final = "ev_plugged"
CONF_EV_POWER: Final = "ev_power"
CONF_EV_CALENDAR: Final = "ev_calendar"
CONF_EV_MANUAL_SOC: Final = "ev_manual_soc"
CONF_EV_MANUAL_READY: Final = "ev_manual_ready"
CONF_EV_AMPS: Final = "ev_amps"  # number: charging current (A) - grid import limiter
CONF_EV_SWITCH: Final = "ev_charge_switch"  # switch: charging on/off - grid import limiter
CONF_ALERT_ENTITY: Final = "alert_entity"
CONF_OUTAGE_CALENDAR: Final = "outage_calendar"
CONF_OUTAGE_ENTITY: Final = "outage_entity"
CONF_OUTAGE_THRESHOLD: Final = "outage_threshold"
CONF_DHW_CLIMATE: Final = "dhw_climate"
CONF_DHW_TEMP: Final = "dhw_temperature"

DEFAULT_PREFIX: Final = "deye_falownik"
DEFAULT_WRITE_ACTION: Final = "esphome.deye_modbus_zapisz_harmonogram"
DEFAULT_MODE_SELECT: Final = "select.deye_falownik_ust_tryb_pracy"
DEFAULT_EXPORT_FIRST: Final = "Export First"
DEFAULT_ZERO_EXPORT: Final = "Zero Export To CT"
DEFAULTS: Final = {
    CONF_RCE_TODAY: "sensor.rce_pse_price",
    CONF_RCE_TOMORROW: "sensor.rce_pse_price_tomorrow",
    CONF_SOLCAST_TODAY: "sensor.solcast_pv_forecast_prognoza_na_dzisiaj",
    CONF_SOLCAST_TOMORROW: "sensor.solcast_pv_forecast_prognoza_na_jutro",
    CONF_HP_POWER: "sensor.sprsun_silnik_moc",
    CONF_DHW_CLIMATE: "climate.sprsun_woda_uzytkowa_cwu",
    CONF_DHW_TEMP: "sensor.sprsun_temperatura_wody_uzytkowej",
    CONF_EV_SOC: "sensor.testowe_tesla_ble_904d3c_battery",
    CONF_EV_LIMIT: "number.testowe_tesla_ble_904d3c_charging_limit",
    CONF_EV_PLUGGED: "binary_sensor.testowe_tesla_ble_904d3c_charger",
    CONF_EV_POWER: "sensor.testowe_tesla_ble_904d3c_charger_power",
    CONF_EV_AMPS: "number.testowe_tesla_ble_904d3c_charging_amps",
    CONF_EV_SWITCH: "switch.testowe_tesla_ble_904d3c_charger",
    CONF_OUTAGE_ENTITY: "sensor.deye_falownik_siec_napiecie_l1",
    CONF_OUTAGE_THRESHOLD: 180.0,
}

# --- options ----------------------------------------------------------
OPT_CAPACITY: Final = "capacity_kwh"
OPT_MIN_SOC: Final = "min_soc"
OPT_MAX_SOC: Final = "max_soc"
OPT_MAX_CHARGE: Final = "max_charge_kw"
OPT_MAX_DISCHARGE: Final = "max_discharge_kw"
OPT_EFFICIENCY: Final = "roundtrip_efficiency"
OPT_WEAR: Final = "wear_cost"
OPT_GRID_IMPORT: Final = "grid_import_kw"
OPT_GRID_EXPORT: Final = "grid_export_kw"
OPT_SOC_STEP: Final = "soc_step"
OPT_PRICE_MORNING: Final = "price_morning_peak"
OPT_PRICE_AFTERNOON: Final = "price_afternoon_peak"
OPT_PRICE_OFF: Final = "price_off_peak"
OPT_MORNING_HOURS: Final = "morning_peak_hours"
OPT_AFTERNOON_SUMMER: Final = "afternoon_peak_summer"
OPT_AFTERNOON_WINTER: Final = "afternoon_peak_winter"
OPT_EV_CAPACITY: Final = "ev_capacity_kwh"
OPT_EV_CHARGER_KW: Final = "ev_charger_kw"
OPT_EV_DEFAULT_TARGET: Final = "ev_default_target"
OPT_EV_CHEAP_ONLY: Final = "ev_cheap_hours_only"
OPT_HP_BASE_TEMP: Final = "hp_base_temp"
OPT_HISTORY_WEEKS: Final = "history_weeks"
OPT_HORIZON: Final = "horizon_hours"
OPT_MAX_WRITES: Final = "max_writes_per_day"
OPT_SOC_TOLERANCE: Final = "soc_tolerance"
OPT_FALLBACK_PLAN: Final = "fallback_plan"
OPT_STALE_HOURS: Final = "stale_hours"
OPT_MAX_CHARGE_PRICE: Final = "max_grid_charge_price"
OPT_MIN_SELL_SOC: Final = "min_sell_soc"
OPT_SAFE_SOC: Final = "safe_soc"
OPT_SELL_LOAD_MARGIN: Final = "sell_load_margin"
OPT_SELL_MIN_POWER: Final = "sell_min_power_kw"
OPT_PV_TRUST: Final = "pv_trust"
OPT_MIN_GAIN: Final = "min_gain"
OPT_MAX_CHARGE_SOC: Final = "max_charge_soc"
OPT_FULL_CHARGE_DAYS: Final = "full_charge_days"
OPT_BATTERY_FIRST: Final = "battery_first_in_expensive_hours"
OPT_RESERVE_MARGIN: Final = "reserve_margin"
OPT_ARBITRAGE_MARGIN: Final = "arbitrage_min_margin"
OPT_FORCE_SELL_PRICE: Final = "force_sell_price"
OPT_MAX_CYCLES: Final = "max_cycles_per_day"
OPT_SELL_WITHIN_PV: Final = "sell_within_pv"
OPT_BLOCK_EXPORT_PRICE: Final = "block_export_price"
OPT_ALERT_SOC: Final = "alert_soc"
OPT_ALERT_LEAD: Final = "alert_lead_hours"
OPT_RCE_ESTIMATE: Final = "rce_estimate_share"
OPT_PV_LOW: Final = "pv_pessimistic"
OPT_DHW_BOOSTS: Final = "dhw_boosts"
OPT_DHW_STEPS: Final = "dhw_steps"
OPT_FLEX_LOADS: Final = "flex_loads"
OPT_CLOCK_SYNC: Final = "clock_sync"
OPT_CLOCK_SYNC_SECONDS: Final = "clock_sync_seconds"
OPT_GRID_LIMIT_KW: Final = "grid_limit_kw"
OPT_GRID_LIMIT_TESLA: Final = "grid_limit_tesla"
OPT_GRID_LIMIT_BATTERY: Final = "grid_limit_battery"
OPT_TESLA_LIMIT_MODE: Final = "tesla_limit_mode"
OPT_TESLA_LIMIT_MINUTES: Final = "tesla_limit_minutes"
OPT_BATTERY_LIMIT_MINUTES: Final = "battery_limit_minutes"

OPTION_DEFAULTS: Final = {
    OPT_CAPACITY: 20.0,
    OPT_MIN_SOC: 10,
    OPT_MAX_SOC: 100,
    OPT_MAX_CHARGE: 10.0,
    OPT_MAX_DISCHARGE: 10.0,
    OPT_EFFICIENCY: 0.9,
    OPT_WEAR: 0.10,
    OPT_GRID_IMPORT: 17.0,
    OPT_GRID_EXPORT: 12.0,
    OPT_SOC_STEP: 2,
    OPT_PRICE_MORNING: 1.05,
    OPT_PRICE_AFTERNOON: 1.45,
    OPT_PRICE_OFF: 0.65,
    OPT_MORNING_HOURS: "7-13",
    OPT_AFTERNOON_SUMMER: "19-22",
    OPT_AFTERNOON_WINTER: "16-21",
    OPT_EV_CAPACITY: 75.0,
    OPT_EV_CHARGER_KW: 11.0,
    OPT_EV_DEFAULT_TARGET: 80,
    OPT_EV_CHEAP_ONLY: True,  # the car's own schedule charges only in G13 off-peak hours
    OPT_HP_BASE_TEMP: 15.0,
    OPT_HISTORY_WEEKS: 6,
    OPT_HORIZON: 36,
    OPT_MAX_WRITES: 12,  # hourly buy/sell turns need a roll of the 6 slots every ~4 h
    OPT_SOC_TOLERANCE: 5,
    OPT_FALLBACK_PLAN: "05:00 20 none; 13:00 20 none; 16:00 20 none; 19:00 20 none; 22:00 20 none; 23:00 20 none",
    OPT_STALE_HOURS: 6,
    OPT_MAX_CHARGE_PRICE: 0.0,  # 0 = lowest G13 price
    OPT_MIN_SELL_SOC: 20,
    OPT_SELL_LOAD_MARGIN: 20,  # %; house above the forecast by this while selling limits the sale
    OPT_SAFE_SOC: 40,  # %; long-run level kept with the safe-level switch on
    OPT_PV_TRUST: 50,  # %; PV forecast share trusted for the house reserve in expensive hours
    OPT_SELL_MIN_POWER: 6.0,  # kW; a sell slot caps ALL battery output (house too) at its power
    OPT_MIN_GAIN: 0.5,
    OPT_MAX_CHARGE_SOC: 98,  # everyday charge limit; the last % charge slowly
    OPT_FULL_CHARGE_DAYS: 7,  # full 100 % charge every N days (BMS balancing), 0 = off
    OPT_BATTERY_FIRST: True,  # expensive hours: house from battery, never buy to sell later
    OPT_ARBITRAGE_MARGIN: 0.5,  # PLN/kWh, min. profit to sell energy bought from the grid
    OPT_RESERVE_MARGIN: 30,  # %, extra on top of the forecast house need in expensive hours
    OPT_FORCE_SELL_PRICE: 0.0,  # PLN/kWh; above this RCE price sell even past the house reserve (0 = by the prices)
    OPT_MAX_CYCLES: 2.0,  # full battery cycles a calendar day (discharged kWh / capacity), 0 = no limit
    OPT_SELL_WITHIN_PV: False,  # a calendar month's export never above its PV production
    OPT_BLOCK_EXPORT_PRICE: 0.0,  # PLN/kWh; at or below this RCE price never Export First
    OPT_ALERT_SOC: 100,  # % to charge to on a weather alert / before a planned outage (0 = off)
    OPT_ALERT_LEAD: 2,  # h before a planned outage the battery should already be charged
    # %; hours without a published RCE price count as this share of the usual price (0 = as 0)
    OPT_RCE_ESTIMATE: 70,
    # house reserve counts on Solcast's pessimistic forecast (pv_estimate10) when it is there
    OPT_PV_LOW: True,
    # hot water boosts: 'HH:00-HH:00 target after [peak]' - heat the tank to target once inside
    # the window, then keep `after`; 'peak' = only on days with expensive zones. A temperature is
    # a number or a setpoint name (number.prelumo_dhw_<name>: night, keep, morning, afternoon,
    # evening - a boost to 'evening' runs only with switch.prelumo_dhw_evening on)
    OPT_DHW_BOOSTS: "03:00-07:00 morning keep; 13:00-16:00 afternoon keep peak; 18:00-20:00 evening keep",
    # hot water at fixed times: 'HH:MM temperature [peak]' (run with the hot water schedule switch)
    OPT_DHW_STEPS: "23:30 night",
    # devices run once a day at the cheapest time: 'name HH:00-HH:00 kWh kW [entity_id] [peak]'
    OPT_FLEX_LOADS: "",
    OPT_CLOCK_SYNC: True,  # set the inverter clock to HA time when it drifts
    OPT_CLOCK_SYNC_SECONDS: 30,  # s of drift that triggers the correction
    # grid import limiter: above this load (all phases, or a third of it on one phase) the car's
    # charging and then the battery's grid charging are held back (0 = off). The connection's
    # maximum is grid_import_kw; this threshold must not be above it.
    OPT_GRID_LIMIT_KW: 0.0,
    OPT_GRID_LIMIT_TESLA: True,
    OPT_GRID_LIMIT_BATTERY: True,
    OPT_TESLA_LIMIT_MODE: "reduce",  # reduce | pause | pause_fixed
    OPT_TESLA_LIMIT_MINUTES: 10,  # min. time the car stays limited / stopped
    OPT_BATTERY_LIMIT_MINUTES: 5,  # min. time the battery's grid charging stays limited
}

# --- runtime switches / select (restored state) ------------------------
STRATEGY_OPTIONS: Final = ["self_consumption", "max_grid_trading"]

SERVICE_APPLY_PLAN: Final = "apply_plan"
SERVICE_READ_PLAN: Final = "read_plan"
SERVICE_SET_SLOT: Final = "set_slot"
SERVICE_REPLAN: Final = "replan"

ISSUE_STALE_DATA: Final = "stale_data"
ISSUE_WRITE_FAILED: Final = "write_failed"
ISSUE_CLOCK_DRIFT: Final = "clock_drift"

# the inverter switches slots by its own clock: warn when it is this far from HA time
CLOCK_DRIFT_MAX: Final = timedelta(minutes=5)
# one clock correction at most this often: the read-back comes ~30 s later, a failed write
# must not repeat every tick
CLOCK_SYNC_COOLDOWN: Final = timedelta(minutes=10)
