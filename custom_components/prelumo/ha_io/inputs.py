"""Read Home Assistant states / recorder history and convert them to core data."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.recorder import get_instance, history
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from ..core.forecast.ev import Session
from ..core.forecast.pv import solcast_to_hourly
from ..core.plan import SLOT_COUNT, DayPlan, PlanError, parse_flags, parse_hhmm
from ..core.tariff import parse_rce_records

_LOGGER = logging.getLogger(__name__)
BAD = (STATE_UNAVAILABLE, STATE_UNKNOWN, "", None)


def parse_local(text: str) -> datetime | None:
    dt = dt_util.parse_datetime(text)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=dt_util.get_default_time_zone())
    return dt_util.as_local(dt)


def state_float(hass: HomeAssistant, entity_id: str | None) -> float | None:
    if not entity_id:
        return None
    st = hass.states.get(entity_id)
    if st is None or st.state in BAD:
        return None
    try:
        return float(st.state)
    except ValueError:
        return None


def state_age(hass: HomeAssistant, entity_id: str | None) -> timedelta | None:
    st = hass.states.get(entity_id) if entity_id else None
    if st is None or st.state in BAD:
        return None
    return dt_util.utcnow() - st.last_updated


def clock_drift(hass: HomeAssistant, entity_id: str | None) -> timedelta | None:
    """Inverter clock minus HA wall-clock time at the moment the clock was read.

    Compared as wall-clock (no zone): the inverter keeps local time, so after a DST change
    a clock that was not moved shows up here as a whole hour. ``last_reported`` is the read
    time even when the reading did not change (a stopped clock drifts on)."""
    st = hass.states.get(entity_id) if entity_id else None
    if st is None or st.state in BAD:
        return None
    inv = dt_util.parse_datetime(st.state)
    if inv is None:
        return None
    seen = dt_util.as_local(st.last_reported).replace(tzinfo=None, microsecond=0)
    return inv.replace(tzinfo=None) - seen


def _kw_factor(st: State | None) -> float:
    unit = (st.attributes.get("unit_of_measurement") if st else None) or "W"
    return {"W": 0.001, "kW": 1.0, "MW": 1000.0}.get(unit, 0.001)


def power_kw(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """A power sensor's state in kW (W / kW / MW by its unit), None when unavailable."""
    v = state_float(hass, entity_id)
    return None if v is None else v * _kw_factor(hass.states.get(entity_id))


# --- inverter ------------------------------------------------------------
class InverterEntities:
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix

    def s(self, name: str) -> str:
        return f"sensor.{self.prefix}_{name}"

    @property
    def soc(self) -> str:
        return self.s("bateria_soc")

    @property
    def house(self) -> str:
        return self.s("dom_pobor")

    @property
    def pv(self) -> list[str]:
        return [self.s("pv1_moc"), self.s("pv2_moc")]

    @property
    def grid_import_total(self) -> str:
        return self.s("suma_siec_pobor")

    @property
    def grid_export_total(self) -> str:
        return self.s("suma_siec_oddanie")

    @property
    def battery_power(self) -> str:
        return self.s("bateria_moc")  # W, negative = charging

    @property
    def battery_voltage(self) -> str:
        return self.s("bateria_napiecie")

    @property
    def grid_power(self) -> str:
        return self.s("siec_moc")  # W, positive = import

    @property
    def grid_phases(self) -> list[str]:
        return [self.s(f"siec_moc_l{n}") for n in (1, 2, 3)]

    @property
    def grid_charge_current(self) -> str:
        return f"number.{self.prefix}_ust_prad_ladowania_z_sieci"  # A, battery charging from the grid

    @property
    def battery_charge_total(self) -> str:
        return self.s("suma_bateria_ladowanie")  # kWh, monotonic

    @property
    def battery_discharge_total(self) -> str:
        return self.s("suma_bateria_rozladowanie")  # kWh, monotonic

    @property
    def pv_total(self) -> str:
        return self.s("suma_pv")  # kWh, monotonic

    @property
    def house_total(self) -> str:
        return self.s("suma_dom")

    @property
    def clock(self) -> str:
        return self.s("zegar")  # inverter's own clock, "YYYY-MM-DD HH:MM:SS" local, no zone

    @property
    def max_sell_power(self) -> str:
        return self.s("ust_maks_moc_sprzedazy")

    def slot(self, n: int, field: str) -> str:
        return self.s(f"harmonogram_{n}_{field}")

    def all_slot_entities(self) -> list[str]:
        return [self.slot(n, f) for n in range(1, SLOT_COUNT + 1) for f in ("start", "moc", "soc", "flagi")]


def read_current_plan(hass: HomeAssistant, inv: InverterEntities) -> DayPlan | None:
    start, power, soc, flags = [], [], [], []
    try:
        for n in range(1, SLOT_COUNT + 1):
            vals = [hass.states.get(inv.slot(n, f)) for f in ("start", "moc", "soc", "flagi")]
            if any(v is None or v.state in BAD for v in vals):
                return None
            start.append(parse_hhmm(vals[0].state))
            power.append(int(float(vals[1].state)))
            soc.append(int(float(vals[2].state)))
            flags.append(parse_flags(vals[3].state))
        return DayPlan.from_lists(start, power, soc, flags)
    except (PlanError, ValueError) as err:
        _LOGGER.debug("Inverter plan not readable: %s", err)
        return None


# --- prices & forecasts ----------------------------------------------------
def read_rce(hass: HomeAssistant, entity_ids: list[str | None]) -> dict[datetime, float]:
    out: dict[datetime, float] = {}
    for eid in entity_ids:
        st = hass.states.get(eid) if eid else None
        if st is None:
            continue
        unit = str(st.attributes.get("unit_of_measurement", "")).lower()
        per_mwh = True if "mwh" in unit else (False if "kwh" in unit else None)
        for key in ("prices", "raw_today", "raw_tomorrow", "forecast", "data"):
            recs = st.attributes.get(key)
            if isinstance(recs, list):
                out.update(parse_rce_records(recs, parse_local, per_mwh))
                break
    return out


def read_solcast(
    hass: HomeAssistant, entity_ids: list[str | None], key: str = "pv_estimate", fallback: bool = True
) -> dict[datetime, float]:
    out: dict[datetime, float] = {}
    for eid in entity_ids:
        st = hass.states.get(eid) if eid else None
        if st is None:
            continue
        recs = st.attributes.get("detailedHourly") or st.attributes.get("detailedForecast") or []
        out.update(solcast_to_hourly(recs, parse_local, key, fallback))
    return out


async def read_weather_temps(hass: HomeAssistant, entity_id: str | None) -> dict[datetime, float]:
    if not entity_id:
        return {}
    try:
        resp = await hass.services.async_call(
            "weather", "get_forecasts", {"entity_id": entity_id, "type": "hourly"},
            blocking=True, return_response=True,
        )
    except Exception as err:
        _LOGGER.debug("Weather forecast unavailable: %s", err)
        return {}
    out = {}
    for item in (resp or {}).get(entity_id, {}).get("forecast", []):
        dt = parse_local(str(item.get("datetime")))
        if dt is not None and item.get("temperature") is not None:
            out[dt.replace(minute=0, second=0, microsecond=0)] = float(item["temperature"])
    return out


async def read_calendar(
    hass: HomeAssistant, entity_id: str | None, start: datetime, end: datetime
) -> list[tuple[datetime, float | None]]:
    """Events = departures. A number with % in the summary is the target SoC ('Kraków 90%')."""
    if not entity_id:
        return []
    try:
        resp = await hass.services.async_call(
            "calendar", "get_events",
            {"entity_id": entity_id, "start_date_time": start.isoformat(), "end_date_time": end.isoformat()},
            blocking=True, return_response=True,
        )
    except Exception as err:
        _LOGGER.debug("Calendar unavailable: %s", err)
        return []
    out = []
    for ev in (resp or {}).get(entity_id, {}).get("events", []):
        dt = parse_local(str(ev.get("start")))
        if dt is None:
            continue
        target = None
        for tok in str(ev.get("summary", "")).replace("%", " % ").split():
            if tok.isdigit() and 20 <= int(tok) <= 100:
                target = float(tok)
        out.append((dt, target))
    return out


def alert_active(hass: HomeAssistant, entity_id: str | None) -> bool:
    """Is a weather warning on? (MeteoAlarm binary sensor, or IMGW's warning-count sensor.)"""
    st = hass.states.get(entity_id) if entity_id else None
    if st is None or st.state in BAD:
        return False
    if st.state in (STATE_ON, STATE_OFF):
        return st.state == STATE_ON
    try:  # a count of active warnings
        return float(st.state) > 0
    except ValueError:
        return st.state.lower() not in ("none", "brak", "no_alert", "")


def read_manual_target(
    hass: HomeAssistant, soc_entity: str | None, ready_entity: str | None, now: datetime
) -> tuple[float, datetime] | None:
    soc = state_float(hass, soc_entity)
    st = hass.states.get(ready_entity) if ready_entity else None
    if soc is None or soc <= 0 or st is None or st.state in BAD:
        return None
    a = st.attributes
    if a.get("has_date") and a.get("has_time"):
        ready = parse_local(st.state)
    elif a.get("has_time"):
        h, m = (int(x) for x in st.state.split(":")[:2])
        ready = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if ready <= now:
            ready += timedelta(days=1)
    else:
        return None
    return (soc, ready) if ready and ready > now else None


# --- history (recorder) ----------------------------------------------------
async def hourly_kwh(
    hass: HomeAssistant, entity_ids: list[str], start: datetime, end: datetime
) -> dict[datetime, float]:
    """Sum over entities of the hourly mean power (kW) == kWh per hour, from long-term stats."""
    ids = [e for e in entity_ids if e and hass.states.get(e)]
    if not ids:
        return {}
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, start, end, set(ids), "hour", None, {"mean"}
    )
    out: dict[datetime, float] = {}
    for eid, rows in stats.items():
        f = _kw_factor(hass.states.get(eid))
        for r in rows:
            if r.get("mean") is None:
                continue
            ts = r["start"]
            dt = dt_util.as_local(dt_util.utc_from_timestamp(ts) if isinstance(ts, (int, float)) else ts)
            out[dt] = out.get(dt, 0.0) + max(0.0, float(r["mean"])) * f
    return out


async def last_hour_at_or_above(
    hass: HomeAssistant, entity_id: str, threshold: float, start: datetime, end: datetime
) -> datetime | None:
    """End of the latest hour whose maximum reached ``threshold`` (long-term statistics)."""
    if not hass.states.get(entity_id):
        return None
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, start, end, {entity_id}, "hour", None, {"max"}
    )
    last = None
    for r in stats.get(entity_id, []):
        if r.get("max") is not None and float(r["max"]) >= threshold:
            ts = r["start"]
            last = dt_util.as_local(dt_util.utc_from_timestamp(ts) if isinstance(ts, (int, float)) else ts)
    return last + timedelta(hours=1) if last else None


async def grid_charged_since_low(
    hass: HomeAssistant, inv: InverterEntities, low_soc: float, now: datetime
) -> bool:
    """Has the battery taken energy from the grid since it was last at ``low_soc``?

    Bootstrap for the "grid energy in the battery" flag: since the last hour the SoC touched
    the low level (48 h back at most), grid import above the house consumption went into the
    battery.
    """
    start = now - timedelta(hours=48)
    ids = {inv.soc, inv.grid_import_total, inv.house_total}
    if any(not hass.states.get(e) for e in ids):
        return False
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, start, now, ids, "hour", None, {"min", "change"}
    )
    low_at = start
    for r in stats.get(inv.soc, []):
        if r.get("min") is not None and float(r["min"]) <= low_soc:
            low_at = _stat_start(r)
    imp = {_stat_start(r): float(r.get("change") or 0.0) for r in stats.get(inv.grid_import_total, [])}
    house = {_stat_start(r): float(r.get("change") or 0.0) for r in stats.get(inv.house_total, [])}
    to_battery = sum(max(0.0, v - house.get(t, 0.0)) for t, v in imp.items() if t > low_at)
    return to_battery > 0.5


def _stat_start(r: dict) -> datetime:
    ts = r["start"]
    return dt_util.as_local(dt_util.utc_from_timestamp(ts) if isinstance(ts, (int, float)) else ts)


async def hourly_energy_change(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> dict[datetime, float]:
    """Hourly change of a total_increasing kWh counter."""
    if not hass.states.get(entity_id):
        return {}
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, start, end, {entity_id}, "hour", None, {"change"}
    )
    out = {}
    for r in stats.get(entity_id, []):
        ts = r["start"]
        dt = dt_util.as_local(dt_util.utc_from_timestamp(ts) if isinstance(ts, (int, float)) else ts)
        out[dt] = max(0.0, float(r.get("change") or 0.0))
    return out


async def hourly_mean_temp(
    hass: HomeAssistant, weather_entity: str | None, start: datetime, end: datetime
) -> dict[datetime, float]:
    """Historical outdoor temperature from the weather entity's 'temperature' attribute."""
    if not weather_entity:
        return {}

    def _load() -> dict[datetime, float]:
        states = history.state_changes_during_period(
            hass, start, end, weather_entity, no_attributes=False, include_start_time_state=True
        ).get(weather_entity, [])
        buckets: dict[datetime, list[float]] = {}
        for s in states:
            t = s.attributes.get("temperature")
            if t is None:
                continue
            h = dt_util.as_local(s.last_updated).replace(minute=0, second=0, microsecond=0)
            buckets.setdefault(h, []).append(float(t))
        return {h: sum(v) / len(v) for h, v in buckets.items()}

    return await get_instance(hass).async_add_executor_job(_load)


async def soc_history(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> list[tuple[datetime, float]]:
    """(time, SoC %) state changes, oldest first (raw history, ~10 days)."""

    def _load() -> list[State]:
        return history.state_changes_during_period(
            hass, start, end, entity_id, no_attributes=True, include_start_time_state=True
        ).get(entity_id, [])

    out = []
    for s in await get_instance(hass).async_add_executor_job(_load):
        try:
            out.append((dt_util.as_local(s.last_changed), float(s.state)))
        except (TypeError, ValueError):
            continue
    return out


async def power_history(
    hass: HomeAssistant, entity_id: str, start: datetime, end: datetime
) -> list[tuple[datetime, float]]:
    """(time, kW) state changes of a power sensor, oldest first (raw history)."""
    factor = _kw_factor(hass.states.get(entity_id))
    return [(t, v * factor) for t, v in await soc_history(hass, entity_id, start, end)]


async def ev_sessions(
    hass: HomeAssistant, plugged_entity: str | None, ev_energy: dict[datetime, float],
    start: datetime, end: datetime,
) -> list[Session]:
    if not plugged_entity:
        return []

    def _load() -> list[State]:
        return history.state_changes_during_period(
            hass, start, end, plugged_entity, no_attributes=True, include_start_time_state=True
        ).get(plugged_entity, [])

    states = await get_instance(hass).async_add_executor_job(_load)
    sessions, plug_in = [], None
    for s in states:
        on = s.state == STATE_ON
        ts = dt_util.as_local(s.last_changed)
        if on and plug_in is None:
            plug_in = ts
        elif not on and plug_in is not None and s.state not in BAD:
            energy = sum(v for h, v in ev_energy.items() if plug_in - timedelta(hours=1) < h < ts)
            sessions.append(Session(plug_in, ts, energy))
            plug_in = None
    return sessions


def is_outage(hass: HomeAssistant, entity_id: str | None, threshold: float) -> bool:
    st = hass.states.get(entity_id) if entity_id else None
    if st is None:
        return False
    if entity_id.startswith("binary_sensor."):
        return st.state == STATE_ON  # binary sensor "on" = outage
    if st.state in BAD:
        return False
    try:
        return float(st.state) < threshold
    except ValueError:
        return False


def attr(hass: HomeAssistant, entity_id: str, key: str) -> Any:
    st = hass.states.get(entity_id)
    return st.attributes.get(key) if st else None
