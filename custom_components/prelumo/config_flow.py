"""Config and options flow for Prelumo."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_ALERT_ENTITY,
    CONF_DHW_CLIMATE,
    CONF_DHW_TEMP,
    CONF_EV_AMPS,
    CONF_EV_CALENDAR,
    CONF_EV_LIMIT,
    CONF_EV_MANUAL_READY,
    CONF_EV_MANUAL_SOC,
    CONF_EV_PLUGGED,
    CONF_EV_POWER,
    CONF_EV_SOC,
    CONF_EV_SWITCH,
    CONF_HP_POWER,
    CONF_INVERTER_PREFIX,
    CONF_MODE_EXPORT_FIRST,
    CONF_MODE_SELECT,
    CONF_MODE_ZERO_EXPORT,
    CONF_OUTAGE_CALENDAR,
    CONF_OUTAGE_ENTITY,
    CONF_OUTAGE_THRESHOLD,
    CONF_RCE_TODAY,
    CONF_RCE_TOMORROW,
    CONF_SOLCAST_TODAY,
    CONF_SOLCAST_TOMORROW,
    CONF_WEATHER,
    CONF_WRITE_ACTION,
    DEFAULT_EXPORT_FIRST,
    DEFAULT_MODE_SELECT,
    DEFAULT_PREFIX,
    DEFAULT_WRITE_ACTION,
    DEFAULT_ZERO_EXPORT,
    DEFAULTS,
    DOMAIN,
    OPT_AFTERNOON_SUMMER,
    OPT_AFTERNOON_WINTER,
    OPT_ALERT_LEAD,
    OPT_ALERT_SOC,
    OPT_ARBITRAGE_MARGIN,
    OPT_BATTERY_FIRST,
    OPT_BATTERY_LIMIT_MINUTES,
    OPT_BLOCK_EXPORT_PRICE,
    OPT_CAPACITY,
    OPT_CLOCK_SYNC,
    OPT_CLOCK_SYNC_SECONDS,
    OPT_DHW_BOOSTS,
    OPT_DHW_STEPS,
    OPT_EFFICIENCY,
    OPT_EV_CAPACITY,
    OPT_EV_CHARGER_KW,
    OPT_EV_CHEAP_ONLY,
    OPT_EV_DEFAULT_TARGET,
    OPT_FALLBACK_PLAN,
    OPT_FLEX_LOADS,
    OPT_FORCE_SELL_PRICE,
    OPT_FULL_CHARGE_DAYS,
    OPT_GRID_EXPORT,
    OPT_GRID_IMPORT,
    OPT_GRID_LIMIT_BATTERY,
    OPT_GRID_LIMIT_KW,
    OPT_GRID_LIMIT_TESLA,
    OPT_HISTORY_WEEKS,
    OPT_HORIZON,
    OPT_HP_BASE_TEMP,
    OPT_MAX_CHARGE,
    OPT_MAX_CHARGE_PRICE,
    OPT_MAX_CHARGE_SOC,
    OPT_MAX_CYCLES,
    OPT_MAX_DISCHARGE,
    OPT_MAX_SOC,
    OPT_MAX_WRITES,
    OPT_MIN_GAIN,
    OPT_MIN_SELL_SOC,
    OPT_MIN_SOC,
    OPT_MORNING_HOURS,
    OPT_PRICE_AFTERNOON,
    OPT_PRICE_MORNING,
    OPT_PRICE_OFF,
    OPT_PV_LOW,
    OPT_PV_TRUST,
    OPT_RCE_ESTIMATE,
    OPT_RESERVE_MARGIN,
    OPT_SAFE_SOC,
    OPT_SELL_LOAD_MARGIN,
    OPT_SELL_MIN_POWER,
    OPT_SELL_WITHIN_PV,
    OPT_SOC_STEP,
    OPT_SOC_TOLERANCE,
    OPT_STALE_HOURS,
    OPT_TESLA_LIMIT_MINUTES,
    OPT_TESLA_LIMIT_MODE,
    OPT_WEAR,
    OPTION_DEFAULTS,
)
from .core.dhw import SETPOINTS, DhwError, parse_boosts, parse_steps
from .core.flex import LoadError, parse_loads
from .core.grid_limit import TESLA_MODES
from .core.plan import PlanError
from .core.planner import parse_fallback_plan


def _ent(domain: str | list[str]) -> selector.EntitySelector:
    return selector.EntitySelector(selector.EntitySelectorConfig(domain=domain))


def _num(lo: float, hi: float, step: float, unit: str | None = None) -> selector.NumberSelector:
    cfg: dict[str, Any] = {"min": lo, "max": hi, "step": step, "mode": selector.NumberSelectorMode.BOX}
    if unit:  # HA rejects unit_of_measurement=None
        cfg["unit_of_measurement"] = unit
    return selector.NumberSelector(selector.NumberSelectorConfig(**cfg))


def _opt(key: str, data: dict) -> Any:
    """vol.Optional with a suggested value (so cleared fields stay cleared)."""
    return vol.Optional(key, description={"suggested_value": data.get(key, DEFAULTS.get(key))})


def _source_fields() -> dict[str, selector.EntitySelector]:
    return {
        CONF_RCE_TODAY: _ent("sensor"),
        CONF_RCE_TOMORROW: _ent("sensor"),
        CONF_SOLCAST_TODAY: _ent("sensor"),
        CONF_SOLCAST_TOMORROW: _ent("sensor"),
        CONF_WEATHER: _ent("weather"),
        CONF_HP_POWER: _ent("sensor"),
        CONF_DHW_CLIMATE: _ent("climate"),
        CONF_DHW_TEMP: _ent("sensor"),
        CONF_OUTAGE_ENTITY: _ent(["sensor", "binary_sensor"]),
        CONF_ALERT_ENTITY: _ent(["binary_sensor", "sensor"]),
        CONF_OUTAGE_CALENDAR: _ent("calendar"),
    }


def _ev_fields() -> dict[str, selector.EntitySelector]:
    return {
        CONF_EV_SOC: _ent("sensor"),
        CONF_EV_LIMIT: _ent(["number", "sensor"]),
        CONF_EV_PLUGGED: _ent("binary_sensor"),
        CONF_EV_POWER: _ent("sensor"),
        CONF_EV_CALENDAR: _ent("calendar"),
        CONF_EV_MANUAL_SOC: _ent("input_number"),
        CONF_EV_MANUAL_READY: _ent("input_datetime"),
        CONF_EV_AMPS: _ent("number"),
        CONF_EV_SWITCH: _ent("switch"),
    }


_ENTITY_KEYS = (*_source_fields(), *_ev_fields())


def _hours_range(text: str) -> bool:
    try:
        a, b = (int(x) for x in text.split("-"))
    except ValueError:
        return False
    return 0 <= a < b <= 24


class PrelumoConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors: dict[str, str] = {}
        if user_input is not None:
            prefix = user_input[CONF_INVERTER_PREFIX]
            if self.hass.states.get(f"sensor.{prefix}_bateria_soc") is None:
                errors[CONF_INVERTER_PREFIX] = "inverter_not_found"
            elif "." not in user_input[CONF_WRITE_ACTION]:
                errors[CONF_WRITE_ACTION] = "invalid_action"
            else:
                self._data.update(user_input)
                return await self.async_step_sources()
        schema = vol.Schema({
            vol.Required(CONF_INVERTER_PREFIX, default=DEFAULT_PREFIX): str,
            vol.Required(CONF_WRITE_ACTION, default=DEFAULT_WRITE_ACTION): str,
            vol.Required(CONF_MODE_SELECT, default=DEFAULT_MODE_SELECT): _ent("select"),
            vol.Required(CONF_MODE_EXPORT_FIRST, default=DEFAULT_EXPORT_FIRST): str,
            vol.Required(CONF_MODE_ZERO_EXPORT, default=DEFAULT_ZERO_EXPORT): str,
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_sources(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_ev()
        d = self._data
        schema = vol.Schema({
            **{_opt(k, d): sel for k, sel in _source_fields().items()},
            vol.Optional(CONF_OUTAGE_THRESHOLD, default=DEFAULTS[CONF_OUTAGE_THRESHOLD]): _num(0, 300, 1, "V"),
        })
        return self.async_show_form(step_id="sources", data_schema=schema)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change inverter / source / Tesla entities without removing the entry."""
        entry = self._get_reconfigure_entry()
        if user_input is not None:
            data = {**entry.data, **user_input}
            for key in _ENTITY_KEYS:  # cleared optional field -> remove
                if key not in user_input:
                    data.pop(key, None)
            return self.async_update_reload_and_abort(entry, data=data)
        d = {**DEFAULTS, **entry.data}
        schema = vol.Schema({
            vol.Required(CONF_WRITE_ACTION, default=d.get(CONF_WRITE_ACTION, DEFAULT_WRITE_ACTION)): str,
            vol.Required(CONF_MODE_SELECT, default=d.get(CONF_MODE_SELECT, DEFAULT_MODE_SELECT)): _ent("select"),
            **{_opt(k, d): sel for k, sel in _source_fields().items()},
            vol.Optional(CONF_OUTAGE_THRESHOLD, default=d[CONF_OUTAGE_THRESHOLD]): _num(0, 300, 1, "V"),
            **{_opt(k, d): sel for k, sel in _ev_fields().items()},
        })
        return self.async_show_form(step_id="reconfigure", data_schema=schema)

    async def async_step_ev(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._data.update(user_input)
            return self.async_create_entry(title="Prelumo", data=self._data, options=dict(OPTION_DEFAULTS))
        schema = vol.Schema({_opt(k, self._data): sel for k, sel in _ev_fields().items()})
        return self.async_show_form(step_id="ev", data_schema=schema)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return PrelumoOptionsFlow()


class PrelumoOptionsFlow(OptionsFlow):
    """Battery, tariff, EV, planner and backup-plan parameters."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            for key in (OPT_MORNING_HOURS, OPT_AFTERNOON_SUMMER, OPT_AFTERNOON_WINTER):
                if not _hours_range(user_input[key]):
                    errors[key] = "invalid_hours"
            try:
                parse_fallback_plan(user_input[OPT_FALLBACK_PLAN])
            except (PlanError, ValueError):
                errors[OPT_FALLBACK_PLAN] = "invalid_plan"
            runtime = getattr(self.config_entry, "runtime_data", None)
            setpoints = runtime.dhw.setpoints if runtime is not None else SETPOINTS
            try:
                parse_boosts(user_input[OPT_DHW_BOOSTS], setpoints)
            except DhwError:
                errors[OPT_DHW_BOOSTS] = "invalid_dhw_boosts"
            user_input.setdefault(OPT_DHW_STEPS, "")  # a cleared field
            try:
                parse_steps(user_input[OPT_DHW_STEPS], setpoints)
            except DhwError:
                errors[OPT_DHW_STEPS] = "invalid_dhw_steps"
            user_input.setdefault(OPT_FLEX_LOADS, "")  # a cleared field
            try:
                parse_loads(user_input[OPT_FLEX_LOADS])
            except LoadError:
                errors[OPT_FLEX_LOADS] = "invalid_flex_loads"
            if user_input[OPT_MIN_SOC] >= user_input[OPT_MAX_SOC]:
                errors[OPT_MIN_SOC] = "invalid_soc_range"
            if not user_input[OPT_MIN_SOC] <= user_input[OPT_SAFE_SOC] < user_input[OPT_MAX_SOC]:
                errors[OPT_SAFE_SOC] = "invalid_safe_soc"
            if user_input[OPT_GRID_LIMIT_KW] > user_input[OPT_GRID_IMPORT]:
                errors[OPT_GRID_LIMIT_KW] = "invalid_grid_limit"
            if not errors:
                return self.async_create_entry(data=user_input)
        o = {**OPTION_DEFAULTS, **self.config_entry.options, **(user_input or {})}

        def req(key: str) -> vol.Required:
            return vol.Required(key, default=o[key])

        schema = vol.Schema({
            req(OPT_CAPACITY): _num(1, 200, 0.1, "kWh"),
            req(OPT_MIN_SOC): _num(0, 100, 1, "%"),
            req(OPT_MAX_SOC): _num(0, 100, 1, "%"),
            req(OPT_MAX_CHARGE_SOC): _num(50, 100, 1, "%"),
            req(OPT_FULL_CHARGE_DAYS): _num(0, 60, 1, "d"),
            req(OPT_ALERT_SOC): _num(0, 100, 1, "%"),
            req(OPT_ALERT_LEAD): _num(0, 24, 1, "h"),
            req(OPT_MAX_CHARGE): _num(0.5, 30, 0.1, "kW"),
            req(OPT_MAX_DISCHARGE): _num(0.5, 30, 0.1, "kW"),
            req(OPT_EFFICIENCY): _num(0.5, 1, 0.01),
            req(OPT_WEAR): _num(0, 2, 0.01, "PLN/kWh"),
            req(OPT_GRID_IMPORT): _num(1, 100, 0.1, "kW"),
            req(OPT_GRID_EXPORT): _num(0, 100, 0.1, "kW"),
            req(OPT_GRID_LIMIT_KW): _num(0, 100, 0.1, "kW"),
            req(OPT_GRID_LIMIT_TESLA): selector.BooleanSelector(),
            req(OPT_TESLA_LIMIT_MODE): selector.SelectSelector(selector.SelectSelectorConfig(
                options=list(TESLA_MODES), translation_key=OPT_TESLA_LIMIT_MODE,
                mode=selector.SelectSelectorMode.DROPDOWN)),
            req(OPT_TESLA_LIMIT_MINUTES): _num(1, 240, 1, "min"),
            req(OPT_GRID_LIMIT_BATTERY): selector.BooleanSelector(),
            req(OPT_BATTERY_LIMIT_MINUTES): _num(1, 240, 1, "min"),
            req(OPT_PRICE_MORNING): _num(0, 5, 0.001, "PLN/kWh"),
            req(OPT_PRICE_AFTERNOON): _num(0, 5, 0.001, "PLN/kWh"),
            req(OPT_PRICE_OFF): _num(0, 5, 0.001, "PLN/kWh"),
            req(OPT_MAX_CHARGE_PRICE): _num(0, 5, 0.001, "PLN/kWh"),
            req(OPT_MIN_SELL_SOC): _num(0, 100, 1, "%"),
            req(OPT_SAFE_SOC): _num(0, 100, 1, "%"),
            req(OPT_SELL_LOAD_MARGIN): _num(0, 200, 5, "%"),
            req(OPT_SELL_MIN_POWER): _num(0, 20, 0.1, "kW"),
            req(OPT_FORCE_SELL_PRICE): _num(0, 10, 0.01, "PLN/kWh"),
            req(OPT_MAX_CYCLES): _num(0, 10, 0.1),
            req(OPT_SELL_WITHIN_PV): selector.BooleanSelector(),
            req(OPT_BLOCK_EXPORT_PRICE): _num(-1, 5, 0.01, "PLN/kWh"),
            req(OPT_BATTERY_FIRST): selector.BooleanSelector(),
            req(OPT_RESERVE_MARGIN): _num(0, 200, 5, "%"),
            req(OPT_PV_TRUST): _num(0, 100, 5, "%"),
            req(OPT_PV_LOW): selector.BooleanSelector(),
            req(OPT_RCE_ESTIMATE): _num(0, 100, 5, "%"),
            req(OPT_ARBITRAGE_MARGIN): _num(0, 5, 0.01, "PLN/kWh"),
            req(OPT_MORNING_HOURS): str,
            req(OPT_AFTERNOON_SUMMER): str,
            req(OPT_AFTERNOON_WINTER): str,
            req(OPT_EV_CAPACITY): _num(10, 200, 0.5, "kWh"),
            req(OPT_EV_CHARGER_KW): _num(1, 22, 0.1, "kW"),
            req(OPT_EV_DEFAULT_TARGET): _num(20, 100, 1, "%"),
            req(OPT_EV_CHEAP_ONLY): selector.BooleanSelector(),
            req(OPT_HP_BASE_TEMP): _num(5, 25, 0.5, "°C"),
            req(OPT_DHW_BOOSTS): str,
            vol.Optional(OPT_DHW_STEPS, description={"suggested_value": o[OPT_DHW_STEPS]}): str,
            vol.Optional(OPT_FLEX_LOADS, description={"suggested_value": o[OPT_FLEX_LOADS]}): selector.TextSelector(
                selector.TextSelectorConfig(multiline=True)),
            req(OPT_HISTORY_WEEKS): _num(1, 26, 1),
            req(OPT_HORIZON): _num(24, 48, 1, "h"),
            req(OPT_SOC_STEP): _num(1, 10, 1, "%"),
            req(OPT_MAX_WRITES): _num(1, 24, 1),
            req(OPT_SOC_TOLERANCE): _num(1, 50, 1, "%"),
            req(OPT_MIN_GAIN): _num(0, 50, 0.1, "PLN"),
            req(OPT_STALE_HOURS): _num(1, 48, 1, "h"),
            req(OPT_CLOCK_SYNC): selector.BooleanSelector(),
            req(OPT_CLOCK_SYNC_SECONDS): _num(5, 600, 1, "s"),
            req(OPT_FALLBACK_PLAN): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
        })
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
