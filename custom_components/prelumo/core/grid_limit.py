"""Grid import limiter: keep the connection below a load threshold by holding back the car's
charging (Tesla) and the battery's grid charging. Pure logic, no Home Assistant.

Over the threshold - the total of the three phases above X kW or any phase above X/3 - the
limiter cuts the car first (lower charging current, or stop charging) and the battery's grid
charge current after it. Each cut device stays limited for at least its minimum time; then its
current goes back up in steps while there is room below the threshold, the battery first (last
limited, first restored), the car after it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

PHASE_V = 230.0  # V; one amp more on one phase is this many W on that phase
TESLA_MIN_A = 5  # below this a Tesla charges badly: stop it instead
TESLA_STEP_A = 2  # A added per step when the car's current goes back up
BATTERY_STEP_SHARE = 0.25  # share of the original battery current added per step
BATTERY_MIN_STEP_A = 5  # smaller battery changes are not worth a register write
SETTLE = {"tesla": timedelta(seconds=60), "battery": timedelta(seconds=30)}  # a cut shows after this
STEP_EVERY = timedelta(seconds=60)  # one restore step a minute at most per device
HAND_AFTER = timedelta(minutes=3)  # a setting unlike ours this long after our change: by hand
MARGIN_KW = 0.3  # room kept below the threshold when restoring (no flapping at the edge)

TESLA_MODES = ("reduce", "pause", "pause_fixed")


@dataclass(frozen=True)
class LimitConfig:
    limit_kw: float  # X: total of the three phases; 0 = limiter off
    tesla: bool = True
    battery: bool = True
    tesla_mode: str = "reduce"  # reduce | pause (until room, min. N min) | pause_fixed (N min)
    tesla_minutes: float = 10.0
    battery_minutes: float = 5.0
    can_pause: bool = True  # the car's charge switch is known (else it only goes down to 5 A)

    @property
    def phase_kw(self) -> float:
        return self.limit_kw / 3

    @property
    def active(self) -> bool:
        return self.limit_kw > 0 and (self.tesla or self.battery)


@dataclass
class Reading:
    total_kw: float | None  # grid import, all phases (negative = export)
    phases_kw: tuple[float, ...] = ()  # per phase, empty when not known
    # car
    tesla_amps: float | None = None  # charging current setting (A)
    tesla_kw: float | None = None  # charging power now
    tesla_on: bool | None = None  # the charge switch
    tesla_plugged: bool | None = None
    # battery
    battery_a: float | None = None  # grid charge current setting (A)
    battery_charge_kw: float = 0.0  # battery charging power now (>= 0)
    battery_v: float = 52.0

    def over_kw(self, cfg: LimitConfig) -> tuple[float, float]:
        """(total excess, worst phase excess) in kW; negative = room left."""
        total = (self.total_kw or 0.0) - cfg.limit_kw
        phase = max((p - cfg.phase_kw for p in self.phases_kw), default=-math.inf)
        return total, phase


@dataclass
class DeviceLimit:
    original: float  # setting before the limiter touched it (A)
    value: float  # setting now (A); 0 = car stopped
    since: datetime  # last cut
    changed: datetime  # last change of any kind
    paused: bool = False  # car: charging switched off by the limiter
    kw_per_amp: float = 3 * 0.23  # car: kW per amp measured at the cut (its phases)

    def to_dict(self) -> dict[str, Any]:
        return {"original": self.original, "value": self.value, "since": self.since.isoformat(),
                "changed": self.changed.isoformat(), "paused": self.paused, "kw_per_amp": self.kw_per_amp}

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> DeviceLimit | None:
        if not d:
            return None
        try:
            return cls(float(d["original"]), float(d["value"]), datetime.fromisoformat(d["since"]),
                       datetime.fromisoformat(d["changed"]), bool(d.get("paused")),
                       float(d.get("kw_per_amp") or 3 * 0.23))
        except (KeyError, TypeError, ValueError):
            return None


@dataclass(frozen=True)
class Action:
    device: str  # tesla | battery
    kind: str  # amps | switch
    value: float | bool
    reason: str


@dataclass
class LimiterState:
    tesla: DeviceLimit | None = None
    battery: DeviceLimit | None = None
    last_reason: str | None = None
    events: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"tesla": self.tesla.to_dict() if self.tesla else None,
                "battery": self.battery.to_dict() if self.battery else None,
                "last_reason": self.last_reason}

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> LimiterState:
        d = d or {}
        return cls(DeviceLimit.from_dict(d.get("tesla")), DeviceLimit.from_dict(d.get("battery")),
                   d.get("last_reason"))

    @property
    def limiting(self) -> bool:
        return self.tesla is not None or self.battery is not None


def _tesla_kw_per_amp(r: Reading) -> float:
    """kW the car draws per amp of its setting (all its phases); 3 phases when not measured."""
    if r.tesla_kw and r.tesla_amps and r.tesla_kw > 0.3 and r.tesla_amps > 0:
        return max(0.2, min(0.75, r.tesla_kw / r.tesla_amps))
    return 3 * PHASE_V / 1000


def _amps_for(total_kw: float, phase_kw: float, kw_per_amp: float, phase_kw_per_amp: float) -> int:
    """Amps to take off so both the total and the worst phase fit (inputs: excess kW, > 0)."""
    need = 0.0
    if total_kw > 0:
        need = total_kw / kw_per_amp
    if phase_kw > 0:
        need = max(need, phase_kw / phase_kw_per_amp)
    return math.ceil(need - 1e-9)


def _room_amps(total_room: float, phase_room: float, kw_per_amp: float, phase_kw_per_amp: float) -> int:
    """Amps that fit back below the threshold minus the margin (both the total and each phase)."""
    room = (total_room - MARGIN_KW) / kw_per_amp
    if phase_room != math.inf:
        room = min(room, (phase_room - MARGIN_KW / 3) / phase_kw_per_amp)
    return max(0, math.floor(room + 1e-9))


def tesla_charging(r: Reading) -> bool:
    return bool(r.tesla_plugged is not False and r.tesla_on is not False and (r.tesla_kw or 0) > 0.3
                and (r.tesla_amps or 0) > 0)


def step(cfg: LimitConfig, st: LimiterState, r: Reading, now: datetime) -> list[Action]:
    """One look at the connection: the actions to take now (``st`` is updated in place)."""
    if not cfg.active or r.total_kw is None:
        return release_all(st, r, now, "limiter off" if not cfg.active else None)
    acts: list[Action] = []
    acts += _adopt_manual(cfg, st, r, now)
    total, phase = r.over_kw(cfg)
    # a cut shows in the reading only after a while: count it as done until then
    pend_total = pend_phase = 0.0
    for name, lim in (("tesla", st.tesla), ("battery", st.battery)):
        if lim is not None and now - lim.changed < SETTLE[name]:
            kpa = _tesla_kw_per_amp(r) if name == "tesla" else r.battery_v / 1000
            ppa = PHASE_V / 1000 if name == "tesla" else r.battery_v / 3000
            seen = _device_kw_now(name, r)
            expected = lim.value * kpa
            if seen is not None and seen > expected:
                pend_total += seen - expected
                pend_phase += (seen - expected) * ppa / kpa
    total -= pend_total
    phase -= pend_phase
    if total > 0 or phase > 0:
        acts += _cut(cfg, st, r, now, total, phase)
    else:
        acts += _restore(cfg, st, r, now, -total, -phase)
    return acts


def _device_kw_now(name: str, r: Reading) -> float | None:
    return r.tesla_kw if name == "tesla" else r.battery_charge_kw


def _adopt_manual(cfg: LimitConfig, st: LimiterState, r: Reading, now: datetime) -> list[Action]:
    """A limited device left, was switched off in the options or was changed by hand: let it go."""
    acts: list[Action] = []
    t = st.tesla
    if t is not None:
        settled = now - t.changed >= HAND_AFTER  # readings (BLE) lag our own changes
        if not cfg.tesla:
            if r.tesla_amps is None or abs(r.tesla_amps - t.original) >= 1:
                acts.append(Action("tesla", "amps", t.original, "car not limited - current restored"))
            if t.paused and r.tesla_plugged is not False:
                acts.append(Action("tesla", "switch", True, "car not limited - charging again"))
            st.tesla = None
        elif r.tesla_plugged is False:  # unplugged: its next session starts at the usual current
            if r.tesla_amps is not None and abs(r.tesla_amps - t.original) >= 1:
                acts.append(Action("tesla", "amps", t.original, "car unplugged - current restored"))
            st.tesla = None
        elif settled and ((t.paused and r.tesla_on is True) or (
                not t.paused and r.tesla_amps is not None and abs(r.tesla_amps - t.value) >= 1
                and abs(r.tesla_amps - t.original) >= 1)):
            st.tesla = None
            st.events.append("tesla: changed by hand")
    b = st.battery
    if b is not None:
        if not cfg.battery:
            acts.append(Action("battery", "amps", b.original, "battery not limited - current restored"))
            st.battery = None
        elif (now - b.changed >= HAND_AFTER and r.battery_a is not None
              and abs(r.battery_a - b.value) >= 1 and abs(r.battery_a - b.original) >= 1):
            st.battery = None
            st.events.append("battery: changed by hand")
    return acts


def _cut(cfg: LimitConfig, st: LimiterState, r: Reading, now: datetime, total: float, phase: float) -> list[Action]:
    acts: list[Action] = []
    why = f"grid {r.total_kw:.1f} kW" + (f", phase max {max(r.phases_kw):.1f} kW" if r.phases_kw else "")
    # 1) the car
    if cfg.tesla and (st.tesla is None or not st.tesla.paused) and tesla_charging(r):
        lim = st.tesla
        if lim is None or now - lim.changed >= SETTLE["tesla"]:
            kpa = _tesla_kw_per_amp(r)
            cur = float(r.tesla_amps or 0)
            need = _amps_for(total, phase, kpa, PHASE_V / 1000)
            new = cur - need
            orig = lim.original if lim else cur
            pause = cfg.can_pause and (cfg.tesla_mode != "reduce" or new < TESLA_MIN_A)
            if not pause:
                new = max(new, float(TESLA_MIN_A))
            taken_a = cur if pause else cur - new
            if taken_a > 0:
                if pause:
                    st.tesla = DeviceLimit(orig, 0, now, now, paused=True, kw_per_amp=kpa)
                    acts.append(Action("tesla", "switch", False, f"{why} - car charging stopped"))
                else:
                    st.tesla = DeviceLimit(orig, new, now, now, kw_per_amp=kpa)
                    acts.append(Action("tesla", "amps", new, f"{why} - car {cur:.0f} -> {new:.0f} A"))
                total -= taken_a * kpa
                phase -= taken_a * PHASE_V / 1000
                st.last_reason = acts[-1].reason
    # 2) the battery's grid charging, for what the car could not take
    if (total > 0 or phase > 0) and cfg.battery and r.battery_a is not None and r.battery_charge_kw > 0.3:
        lim = st.battery
        if lim is None or now - lim.changed >= SETTLE["battery"]:
            v = r.battery_v
            # the setting may be above what the battery takes now: cut from what it takes
            eff = min(float(r.battery_a), r.battery_charge_kw * 1000 / v)
            need = _amps_for(total, phase, v / 1000, v / 3000)
            new = max(0.0, math.floor(eff - need))
            if new < r.battery_a - 0.5:
                orig = lim.original if lim else float(r.battery_a)
                st.battery = DeviceLimit(orig, new, now, now)
                acts.append(Action("battery", "amps", new, f"{why} - battery grid charge {r.battery_a:.0f} -> {new:.0f} A"))
                st.last_reason = acts[-1].reason
    return acts


def _restore(cfg: LimitConfig, st: LimiterState, r: Reading, now: datetime, room: float, phase_room: float) -> list[Action]:
    acts: list[Action] = []
    # battery first (limited last), the car only once the battery is back
    b = st.battery
    if b is not None:
        if now - b.since < timedelta(minutes=cfg.battery_minutes) or now - b.changed < STEP_EVERY:
            return acts
        fit = _room_amps(room, phase_room, r.battery_v / 1000, r.battery_v / 3000)
        gap = b.original - b.value
        add = min(fit, max(BATTERY_MIN_STEP_A, math.ceil(b.original * BATTERY_STEP_SHARE)), gap)
        if add >= gap:
            acts.append(Action("battery", "amps", b.original, "room on the connection - battery back to full"))
            st.battery = None
        elif add >= BATTERY_MIN_STEP_A:
            b.value, b.changed = b.value + add, now
            acts.append(Action("battery", "amps", b.value, f"room on the connection - battery {b.value:.0f} A"))
        if acts:
            st.last_reason = acts[-1].reason
        return acts
    t = st.tesla
    if t is None:
        return acts
    if r.tesla_plugged is False:
        st.tesla = None
        return acts
    minutes = timedelta(minutes=cfg.tesla_minutes)
    if now - t.since < minutes or now - t.changed < STEP_EVERY:
        return acts
    kpa = _tesla_kw_per_amp(r) if tesla_charging(r) else t.kw_per_amp
    if t.paused:
        if cfg.tesla_mode == "pause_fixed":
            start_a = t.original
        else:
            fit = _room_amps(room, phase_room, kpa, PHASE_V / 1000)
            if fit < TESLA_MIN_A:
                return acts  # charging again would go over: wait
            start_a = min(t.original, float(fit))  # then up in steps
        t.paused, t.value, t.changed = False, start_a, now
        if r.tesla_amps is None or abs(r.tesla_amps - start_a) >= 1:
            acts.append(Action("tesla", "amps", start_a, f"car back at {start_a:.0f} A"))
        acts.append(Action("tesla", "switch", True, "room on the connection - car charging again"))
        st.last_reason = acts[-1].reason
        if start_a >= t.original:
            st.tesla = None
        return acts
    fit = _room_amps(room, phase_room, kpa, PHASE_V / 1000)
    add = min(fit, TESLA_STEP_A, t.original - t.value)
    if add >= 1:
        t.value, t.changed = t.value + add, now
        acts.append(Action("tesla", "amps", t.value, f"room on the connection - car {t.value:.0f} A"))
        st.last_reason = acts[-1].reason
        if t.value >= t.original:
            st.tesla = None
    return acts


def release_all(st: LimiterState, r: Reading, now: datetime, reason: str | None) -> list[Action]:
    """Give everything back at once (limiter switched off)."""
    if reason is None:  # no reading: hold what is set
        return []
    acts: list[Action] = []
    if st.battery is not None:
        acts.append(Action("battery", "amps", st.battery.original, f"{reason} - battery current restored"))
    if st.tesla is not None:
        t = st.tesla
        if r.tesla_amps is None or abs(r.tesla_amps - t.original) >= 1:
            acts.append(Action("tesla", "amps", t.original, f"{reason} - car current restored"))
        if t.paused and r.tesla_plugged is not False:
            acts.append(Action("tesla", "switch", True, f"{reason} - car charging again"))
    if acts:
        st.last_reason = acts[-1].reason
    st.tesla = st.battery = None
    return acts
