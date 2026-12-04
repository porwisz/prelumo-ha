"""Grid import limiter (options "Grid load limit"): holds back the car's charging and the
battery's grid charging while the connection is loaded above the threshold.

Looked at every 30 s and whenever the inverter's grid power changes (at most every 10 s). The
car is cut first (lower current, or charging stopped), the battery's grid charge current next;
both come back in steps after their minimum time. The logic is in ``core.grid_limit``.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import Event, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import (
    CONF_EV_AMPS,
    CONF_EV_PLUGGED,
    CONF_EV_POWER,
    CONF_EV_SWITCH,
    OPT_BATTERY_LIMIT_MINUTES,
    OPT_GRID_LIMIT_BATTERY,
    OPT_GRID_LIMIT_KW,
    OPT_GRID_LIMIT_TESLA,
    OPT_TESLA_LIMIT_MINUTES,
    OPT_TESLA_LIMIT_MODE,
    OPTION_DEFAULTS,
)
from .core.grid_limit import Action, LimitConfig, LimiterState, Reading, step
from .ha_io import inputs as io

if TYPE_CHECKING:
    from .coordinator import PrelumoCoordinator

_LOGGER = logging.getLogger(__name__)

EVENT_LIMIT = "prelumo_grid_limit"
FAST_EVERY = timedelta(seconds=10)
EVENTS_KEPT = 20


class GridLimiter:
    def __init__(self, coord: PrelumoCoordinator) -> None:
        self.coord = coord
        self.state = LimiterState()
        self.history: list[str] = []  # last actions, newest first
        self.last_reading: Reading | None = None
        self._lock = asyncio.Lock()
        self._last_run: datetime | None = None

    @property
    def enabled(self) -> bool | None:
        """The limiter switch; None until it has restored its state."""
        return self.coord.grid_limit_on

    # --- setup -------------------------------------------------------------
    def start(self) -> None:
        inv = self.coord.inv
        ids = [inv.grid_power, *inv.grid_phases]
        self.coord._unsub.append(async_track_state_change_event(self.coord.hass, ids, self._on_grid))

    @callback
    def _on_grid(self, _event: Event) -> None:
        now = dt_util.now()
        if self._last_run is not None and now - self._last_run < FAST_EVERY:
            return
        if not self.config().active or self._lock.locked():
            return
        self.coord.config_entry.async_create_background_task(
            self.coord.hass, self.run(now), "prelumo_grid_limit"
        )

    # --- config / reading ----------------------------------------------------
    def config(self) -> LimitConfig:
        o = {**OPTION_DEFAULTS, **self.coord.opt}
        c = self.coord.conf
        on = bool(self.enabled)
        return LimitConfig(
            limit_kw=float(o[OPT_GRID_LIMIT_KW]) if on else 0.0,
            tesla=bool(o[OPT_GRID_LIMIT_TESLA]) and bool(c.get(CONF_EV_AMPS) or c.get(CONF_EV_SWITCH)),
            # the battery's current is an inverter register: not in shadow mode / with auto off
            battery=bool(o[OPT_GRID_LIMIT_BATTERY]) and not self.coord.shadow and self.coord.auto_mode,
            tesla_mode=str(o[OPT_TESLA_LIMIT_MODE]),
            tesla_minutes=float(o[OPT_TESLA_LIMIT_MINUTES]),
            battery_minutes=float(o[OPT_BATTERY_LIMIT_MINUTES]),
            can_pause=bool(c.get(CONF_EV_SWITCH)),
        )

    def read(self) -> Reading:
        hass, inv, c = self.coord.hass, self.coord.inv, self.coord.conf
        phases = [io.power_kw(hass, e) for e in inv.grid_phases]
        sw = hass.states.get(c[CONF_EV_SWITCH]) if c.get(CONF_EV_SWITCH) else None
        plugged = hass.states.get(c[CONF_EV_PLUGGED]) if c.get(CONF_EV_PLUGGED) else None
        bat = io.power_kw(hass, inv.battery_power)  # negative = charging
        amps = io.state_float(hass, c.get(CONF_EV_AMPS))
        return Reading(
            total_kw=io.power_kw(hass, inv.grid_power),
            phases_kw=tuple(p for p in phases if p is not None) if all(p is not None for p in phases) else (),
            tesla_amps=amps,
            tesla_kw=io.power_kw(hass, c.get(CONF_EV_POWER)) if c.get(CONF_EV_POWER) else None,
            tesla_on=None if sw is None or sw.state not in ("on", "off") else sw.state == "on",
            tesla_plugged=None if plugged is None or plugged.state not in ("on", "off") else plugged.state == "on",
            battery_a=io.state_float(hass, inv.grid_charge_current),
            battery_charge_kw=max(0.0, -(bat or 0.0)),
            battery_v=io.state_float(hass, inv.battery_voltage) or 52.0,
        )

    # --- loop ------------------------------------------------------------------
    async def run(self, now: datetime | None = None) -> None:
        if self.enabled is None:  # the switch has not restored its state yet
            return
        now = now or dt_util.now()
        async with self._lock:
            self._last_run = now
            reading = self.read()
            self.last_reading = reading
            if self.coord.data is not None and self.coord.data.outage:
                return  # no grid: nothing to limit, hold what is set
            before = self.state.to_dict()
            actions = step(self.config(), self.state, reading, now)
            for a in actions:
                await self._do(a, now)
            for e in self.state.events:
                self._note(now, e)
            self.state.events.clear()
            if actions or self.state.to_dict() != before:
                self.coord.save()
                self.coord.async_update_listeners()

    async def _do(self, a: Action, now: datetime) -> None:
        hass, c = self.coord.hass, self.coord.conf
        if a.device == "tesla" and a.kind == "amps":
            domain, service, data = "number", "set_value", {"entity_id": c.get(CONF_EV_AMPS), "value": a.value}
        elif a.device == "tesla":
            domain, service = "switch", "turn_on" if a.value else "turn_off"
            data = {"entity_id": c.get(CONF_EV_SWITCH)}
        else:
            domain, service = "number", "set_value"
            data = {"entity_id": self.coord.inv.grid_charge_current, "value": a.value}
        if not data["entity_id"]:
            return
        try:
            await hass.services.async_call(domain, service, data, blocking=True)
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.warning("Grid limit: %s failed: %s", a.reason, err)
            self._note(now, f"{a.reason} - failed: {err}")
            return
        _LOGGER.info("Grid limit: %s", a.reason)
        self._note(now, a.reason)
        hass.bus.async_fire(EVENT_LIMIT, {"device": a.device, "action": a.kind, "value": a.value,
                                          "reason": a.reason})

    def _note(self, now: datetime, text: str) -> None:
        self.history.insert(0, f"{now:%Y-%m-%d %H:%M:%S} {text}")
        del self.history[EVENTS_KEPT:]

    # --- storage / state -----------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {**self.state.to_dict(), "history": self.history}

    def load(self, data: dict[str, Any] | None) -> None:
        self.state = LimiterState.from_dict(data)
        self.history = list((data or {}).get("history") or [])

    def attrs(self) -> dict[str, Any]:
        cfg = self.config()
        r = self.last_reading
        t, b = self.state.tesla, self.state.battery
        return {
            "threshold_kw": cfg.limit_kw,
            "phase_threshold_kw": round(cfg.phase_kw, 2),
            "grid_kw": round(r.total_kw, 2) if r and r.total_kw is not None else None,
            "phases_kw": [round(p, 2) for p in r.phases_kw] if r else [],
            "tesla": cfg.tesla, "battery": cfg.battery, "tesla_mode": cfg.tesla_mode,
            "tesla_limited": None if t is None else ("stopped" if t.paused else f"{t.value:.0f} A"),
            "tesla_original_a": t.original if t else None,
            "battery_limited_a": b.value if b else None,
            "battery_original_a": b.original if b else None,
            "last_action": self.state.last_reason,
            "history": self.history[:10],
        }
