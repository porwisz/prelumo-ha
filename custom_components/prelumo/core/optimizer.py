"""Hourly battery optimiser — dynamic programming over a discrete SoC grid.

Pure Python. State = (SoC step, "holds grid energy" flag). The flag is used when
grid arbitrage is disabled: after charging from the grid, the battery may not export
until it has been drained to the minimum SoC (the grid energy is assumed used up).

Strategies
- ``self_consumption``: battery never exports; it may still charge from the grid when
  that lowers cost (G13 off-peak -> peak).
- ``max_grid_trading``: battery may export when profitable.
``grid_arbitrage`` (separate switch): may grid-charged energy be sold back.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from enum import StrEnum
from functools import lru_cache

EPS = 0.05  # kWh
INFEASIBLE = 1e6
FULL_CHARGE_PENALTY = 1e3  # PLN; a due full charge is done whenever it is possible at all
SELL_THEN_BUY_KWH = 0.15  # kWh the house may buy in a sell hour after its floor (~0.2 PLN); more breaks a rule
# Objective only (not in reported costs): stored energy "costs" a little per hour, more above
# HIGH_SOC. Among equally cheap hours the battery is charged as late as possible - just before
# the expensive / sell hours - instead of filling up at once and sitting full all night.
HOLD_COST = 0.002  # PLN per kWh above min SoC per hour
HIGH_SOC = 90  # %
HIGH_SOC_HOLD_COST = 0.01  # PLN per kWh above HIGH_SOC per hour
# Objective only: each kWh below the safe level costs this per hour - a sale may dip below it
# when it pays, but the battery is brought back (PV surplus or the next cheap grid hours) soon
SAFE_DEBT_COST = 0.05  # PLN per kWh below safe_soc per hour
SAFE_DEBT_END_HOURS = 12  # the end of the horizon below the safe level counts this many hours
# Above this SoC the grid never rounds the BMS taper away: half a 2 % step is the whole slow
# last % (22 Oct: 99 % at 15:15, planned full by 16:00 - the BMS needed ~75 min more)
TAPER_STRICT_FROM = 98  # %
# Due full charge in the optimiser state: not yet / in the last % (one more charging hour) / done
FULL_NO, FULL_TOPPING, FULL_DONE = 0, 1, 2


class Strategy(StrEnum):
    SELF_CONSUMPTION = "self_consumption"
    MAX_GRID_TRADING = "max_grid_trading"


class HourMode(StrEnum):
    NORMAL = "normal"
    GRID_CHARGE = "grid_charge"
    SELL = "sell"


@dataclass(frozen=True)
class BatteryParams:
    capacity_kwh: float = 20.0
    min_soc: int = 10
    max_soc: int = 100
    max_charge_kw: float = 10.0
    max_discharge_kw: float = 10.0
    roundtrip_efficiency: float = 0.9
    wear_cost: float = 0.10  # PLN per kWh discharged
    grid_import_kw: float = 17.0
    grid_export_kw: float = 12.0
    soc_step: int = 2
    max_grid_charge_price: float | None = None  # PLN/kWh; no grid charging above it (None = no limit)
    min_sell_soc: int = 20  # %; battery never exports below this SoC
    # kW; a Deye sell slot (Export First) caps ALL battery output - the house too - at the slot
    # power, so a sell slot never gets less (a kettle + oven above it would run on the grid)
    sell_min_power_kw: float = 6.0
    # Share of the PV forecast trusted for the house reserve in expensive hours (1.0 = off): before
    # an expensive run the battery should hold what the house needs there if PV gave only this
    # share; the reserve kept while selling is counted the same way.
    pv_trust: float = 1.0
    require_full: bool = False  # periodic 100% charge due: plan must reach max_soc once
    # Above this buy price the battery covers the house first: no buying for the house while the
    # battery is above min SoC (no "buy expensive to sell later"). None = off.
    battery_first_above: float | None = None
    # With battery-first: sell only above a reserve for the house in the following expensive
    # hours (forecast deficit until the next cheap hour) x (1 + margin).
    reserve_margin: float = 0.3
    # With arbitrage on: grid-charged energy is sold only if it earns at least this per kWh
    arbitrage_min_margin: float = 0.0
    # Sell price from which battery-first stops holding energy back: at this price selling beats
    # saving the expensive purchase, so the hour may export down to ``min_sell_soc``. None = off.
    force_sell_above: float | None = None
    # The same, worked out from the prices: the hour sells past the reserve when its sell price
    # is at least the buy price of the expensive hours the reserve is for x (1 + this). None = off.
    reserve_price_margin: float | None = None
    # BMS charge taper: (from SoC %, max battery-side kW) - the last % charge slowly (measured
    # on the Deye: 99 -> 100 % takes ~30 min)
    charge_taper: tuple[tuple[int, float], ...] = ((90, 5.5), (95, 3.0), (98, 1.5), (99, 0.5))
    # Safe level (%, 0 = off): kept for the long run by the plan - charged ahead, no house use
    # planned below it; only a sale may go lower (down to ``min_sell_soc``), then it is refilled.
    # Planning only: the slots that use the battery keep min SoC (backup when the grid is down).
    safe_soc: int = 0

    @property
    def eta(self) -> float:
        return self.roundtrip_efficiency**0.5

    @property
    def house_floor(self) -> int:
        """Lowest SoC the battery discharges to for the house: the safe level when it is on."""
        return max(self.min_soc, min(self.safe_soc, self.max_soc)) if self.safe_soc > 0 else self.min_soc


@dataclass(frozen=True)
class HourInput:
    start: datetime
    pv: float  # kWh
    load: float  # kWh, house + heat pump (excl. EV)
    ev: float  # kWh
    buy: float  # PLN/kWh
    sell: float  # PLN/kWh
    ev_battery_allowed: bool = False
    # the battery already charged from the grid in this clock hour (the running hour only):
    # no sale from the battery in it - buying and selling the same energy within the hour is
    # never planned (9 Nov: grid charge 05:00-05:48, then a sale to 06:00 and a recharge)
    no_sell: bool = False
    # kWh the PV gives on a bad day (Solcast's 10th percentile, bias-corrected); None = unknown,
    # the house reserve then trusts ``pv_trust`` of the forecast
    pv_low: float | None = None
    # grid charging pays here although the buy price is above the cap: a published sell price
    # in the coming hours earns the arbitrage margin on it (see ``charge_for_sale``)
    charge_above_cap: bool = False
    # objective only (not in reported costs): PLN per battery-side kWh discharged in this hour,
    # on top of the wear cost - how the daily cycle limit is kept (see ``cap_discharge``)
    wear_extra: float = 0.0
    # objective only: PLN per kWh exported to the grid in this hour - how the monthly limit
    # "sell no more than the PV produced" is kept (see ``cap_export``)
    sell_extra: float = 0.0
    # hard limit "sell no more than the PV produced": kWh of battery sales this hour's calendar
    # month may still take in the plan (what the month has left plus the plan's own PV in it;
    # 0 = the month has already exported its PV - no sale at all). None = the limit is off.
    # The optimiser refuses any sale at 0; the slot simulator counts the sales against it.
    export_budget: float | None = None
    # hours of this step: below 1 for the running (partial) hour - the inverter's power limits
    # give that much less energy in it
    duration_h: float = 1.0


@dataclass(frozen=True)
class HourPlan:
    start: datetime
    soc_start: int
    soc_end: int
    mode: HourMode
    grid_import: float
    grid_export: float
    grid_charge: float
    battery_export: float
    cost: float

    @property
    def soc_floor(self) -> int:
        return min(self.soc_start, self.soc_end)

    def as_dict(self) -> dict:
        return {
            "start": self.start.isoformat(),
            "soc": self.soc_end,
            "mode": self.mode.value,
            "import": round(self.grid_import, 2),
            "export": round(self.grid_export, 2),
            "cost": round(self.cost, 3),
        }


@dataclass
class OptimizeResult:
    hours: list[HourPlan]
    total_cost: float
    terminal_value: float
    strategy: Strategy
    arbitrage: bool
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Step:
    cost: float
    grid_import: float
    grid_export: float
    grid_charge: float
    battery_export: float


def charge_kw_at(soc: float, p: BatteryParams) -> float:
    """Max battery-side charge power (kW) at ``soc`` %."""
    kw = p.max_charge_kw * p.eta
    for start, lim in p.charge_taper:
        if soc >= start - 1e-9:
            kw = min(kw, lim)
    return kw


@lru_cache(maxsize=4096)
def max_charge_kwh(soc: float, p: BatteryParams, hours: float = 1.0) -> float:
    """Battery-side kWh that fit into ``hours`` starting at ``soc`` %, along the taper."""
    pct_kwh = p.capacity_kwh / 100
    edges = sorted({float(a) for a, _ in p.charge_taper if a > soc} | {float(p.max_soc)})
    out, t, cur = 0.0, hours, soc
    for edge in edges:
        if cur >= p.max_soc - 1e-9 or t <= 1e-9:
            break
        kw = charge_kw_at(cur, p)
        need = (min(edge, p.max_soc) - cur) * pct_kwh
        if kw <= 0:
            break
        if need / kw >= t:
            return out + kw * t
        out += need
        t -= need / kw
        cur = min(edge, p.max_soc)
    return out


def reaches_full(s0: int, p: BatteryParams, hours: float) -> bool:
    """Does a climb from grid state ``s0`` reach ``max_soc`` within ``hours``, along the taper?

    Pessimistic: a state up to TAPER_STRICT_FROM may stand for half a step less (the grid
    rounds up there).
    """
    start = max(0.0, s0 - 0.5 * max(1, p.soc_step)) if s0 <= TAPER_STRICT_FROM else float(s0)
    return max_charge_kwh(start, p, hours) >= (p.max_soc - start) / 100 * p.capacity_kwh - 1e-9


def topping_entry(s0: int, s1: int, p: BatteryParams) -> bool:
    """A climb to ``max_soc`` that takes this hour and the next: the battery ends the hour in
    the last % or two, the next hour (a grid charge to max) completes it."""
    if s1 != p.max_soc or s1 <= TAPER_STRICT_FROM or s0 >= s1:
        return False
    to_strict = (TAPER_STRICT_FROM - s0) / 100 * p.capacity_kwh
    return max_charge_kwh(float(s0), p) >= to_strict - 1e-9 and reaches_full(s0, p, 2.0)


def hold_cost(soc: float, p: BatteryParams) -> float:
    """Objective-only cost (PLN) of keeping the battery at ``soc`` % for one hour."""
    floor = p.house_floor
    return (p.capacity_kwh / 100) * (
        HOLD_COST * max(0.0, soc - floor) + HIGH_SOC_HOLD_COST * max(0.0, soc - HIGH_SOC)
        + SAFE_DEBT_COST * max(0.0, floor - soc))


def sell_free(hours: list[HourInput], p: BatteryParams) -> list[bool]:
    """Per hour: is the sell price high enough to sell instead of holding the energy for the house?

    Either the set price (``force_sell_above``) or, with ``reserve_price_margin``, the price of
    the purchases the energy would save: the dearest buy price of the expensive run the hour
    is in (or that follows it), plus the margin.
    """
    out = [False] * len(hours)
    if p.battery_first_above is None:
        return out
    peak = 0.0  # dearest buy price of the expensive run from this hour on
    for t in range(len(hours) - 1, -1, -1):
        h = hours[t]
        expensive = h.buy > p.battery_first_above + 1e-9
        if expensive:
            peak = max(peak, h.buy)
        if p.force_sell_above is not None and h.sell >= p.force_sell_above - 1e-9:
            out[t] = True
        elif p.reserve_price_margin is not None and peak > 0:
            out[t] = h.sell >= peak * (1 + p.reserve_price_margin) - 1e-9
        if not expensive:
            peak = 0.0
    return out


CHARGE_FOR_SALE_HOURS = 12  # a sale this far ahead may justify charging above the price cap


def charge_for_sale(hours: list[HourInput], published: list[bool], p: BatteryParams) -> list[HourInput]:
    """Mark the hours above the grid-charge price cap where charging still pays.

    The cap keeps the battery from buying at any but the cheapest price. With high sell prices
    the cheap hours are too few to fill it (charging power is limited), so an hour above the cap
    may charge when a *published* sell price within CHARGE_FOR_SALE_HOURS earns
    ``arbitrage_min_margin`` after losses and wear - never on an estimated price.
    """
    if p.max_grid_charge_price is None:
        return hours
    out = list(hours)
    for t, h in enumerate(hours):
        if h.buy <= p.max_grid_charge_price + 1e-9:
            continue
        need = h.buy + p.arbitrage_min_margin
        ahead = range(t + 1, min(len(hours), t + 1 + CHARGE_FOR_SALE_HOURS))
        if any(published[k] and hours[k].sell * p.roundtrip_efficiency - p.wear_cost >= need - 1e-9
               for k in ahead):
            out[t] = replace(h, charge_above_cap=True)
    return out


def trusted_pv(h: HourInput, p: BatteryParams) -> float:
    """PV (kWh) the house reserve counts on in this hour."""
    return h.pv * p.pv_trust if h.pv_low is None else min(h.pv, h.pv_low)


def expensive_reserve(hours: list[HourInput], p: BatteryParams) -> list[float]:
    """Battery-side kWh to keep while selling in each hour for the house in the expensive hours.

    Covers the following expensive hours and, in an expensive hour, that hour itself: a sell
    slot exports at full power and reaches its floor within minutes, so the rest of the hour
    would run on the grid at the expensive price unless the floor keeps this hour's need too.
    """
    out = [0.0] * len(hours)
    if p.battery_first_above is None:
        return out
    acc = 0.0
    free = sell_free(hours, p)
    for t in range(len(hours) - 1, -1, -1):
        h = hours[t]
        if free[t]:
            # this hour may monetise the whole reserve: at this price the sale beats saving the
            # expensive purchases it was kept for (``min_sell_soc`` still protects the battery).
            # Earlier hours keep reserving for the later expensive hours - they are not at a spike.
            out[t] = 0.0
            if h.buy <= p.battery_first_above + 1e-9:
                acc = 0.0
        elif h.buy > p.battery_first_above + 1e-9:
            acc += max(0.0, h.load - trusted_pv(h, p))  # house + heat pump, without the EV
            out[t] = acc * (1 + p.reserve_margin) / p.eta
        else:
            out[t] = acc * (1 + p.reserve_margin) / p.eta
            acc = 0.0  # a cheap hour ends the expensive run
    return out


def pv_risk(hours: list[HourInput], p: BatteryParams) -> list[tuple[float, float] | None]:
    """At index t (SoC entering hour t, the first hour of an expensive run after a cheap hour):
    (battery-side kWh the house needs in the run with PV at ``pv_trust``, the run's buy price).

    Objective only: a shortfall is priced as if bought at that price - the battery is charged
    beforehand when it is cheaper, so a cloudy morning does not run on the expensive grid.
    """
    out: list[tuple[float, float] | None] = [None] * (len(hours) + 1)
    if p.battery_first_above is None or (p.pv_trust >= 1.0 and all(h.pv_low is None for h in hours)):
        return out
    thr = p.battery_first_above + 1e-9
    room = (p.max_soc - p.house_floor) / 100 * p.capacity_kwh
    for t in range(1, len(hours)):
        if hours[t].buy > thr and hours[t - 1].buy <= thr:
            need, k = 0.0, t
            while k < len(hours) and hours[k].buy > thr:
                need += max(0.0, hours[k].load - trusted_pv(hours[k], p))
                k += 1
            out[t] = (min(room, need / p.eta), hours[t].buy)
    return out


def risk_cost(risk: tuple[float, float] | None, stored_kwh: float) -> float:
    """Price of the reserve shortfall (``stored_kwh``: battery energy above the house floor)."""
    if risk is None:
        return 0.0
    need, price = risk
    return max(0.0, need - stored_kwh) * price


def _transition(
    p: BatteryParams, h: HourInput, s0: int, s1: int, strategy: Strategy, may_export: bool,
    reserve: float = 0.0, grid_energy: bool = False, free: bool = False,
) -> _Step | None:
    delta = (s1 - s0) / 100 * p.capacity_kwh  # battery side
    d = h.duration_h
    if delta > 0:
        bus = delta / p.eta
        if bus > p.max_charge_kw * d + 1e-9:
            return None
        # BMS taper: a step of the SoC grid may round up by up to half a step - never above
        # TAPER_STRICT_FROM; a climb to max that needs the next hour too is a topping entry
        slack = 0.5 * max(1, p.soc_step) / 100 * p.capacity_kwh if s1 <= TAPER_STRICT_FROM else 0.0
        if delta > max_charge_kwh(s0, p, d) + slack + 1e-9 and not topping_entry(s0, s1, p):
            return None
    else:
        bus = delta * p.eta  # negative = delivered to the house bus
        if -delta > p.max_discharge_kw * d + 1e-9:
            return None

    total_load = h.load + h.ev
    surplus = max(0.0, h.pv - total_load)
    deficit = max(0.0, total_load - h.pv)
    base_deficit = max(0.0, h.load - h.pv)

    grid_charge = max(0.0, bus - surplus) if bus > 0 else 0.0
    delivered = -bus if bus < 0 else 0.0
    ev_blocked = h.ev > EPS and not h.ev_battery_allowed
    rounding = 0.0  # battery energy the SoC grid forces beyond the need (not sold, not to EV)

    # Expensive hour + battery-first: the battery covers the house fully (down to min SoC)
    if p.battery_first_above is not None and h.buy > p.battery_first_above + 1e-9:
        if bus > 0 and s0 > p.house_floor and base_deficit > EPS and not h.charge_above_cap:
            return None  # charging while the house would buy at this price
        # at a high enough sell price the battery exports instead of covering the house
        if bus <= 0 and not free:
            need = min(base_deficit if ev_blocked else deficit, p.max_discharge_kw * d * p.eta)
            step_kwh = max(1, p.soc_step) / 100 * p.capacity_kwh * p.eta
            # SoC-grid rounding either way: a shortfall below one step is bought (the inverter
            # really covers it from the battery). Only rounding up would waste up to a step
            # every expensive hour and make cheap-hour charging for the house look unprofitable.
            if s1 > p.house_floor and delivered < need - step_kwh - EPS:
                return None
            over = delivered - need
            if EPS < over <= step_kwh + EPS:  # SoC-grid rounding, never a "sale"
                rounding = over
                delivered = need

    if (grid_energy and p.max_grid_charge_price is not None and delivered - deficit <= EPS
            and h.buy <= p.max_grid_charge_price + 1e-9 and min(delivered, deficit) > EPS):
        # cheap hour: energy bought from the grid waits for the expensive hours - a battery
        # cycle to save the cheap price makes no sense (rounding below one SoC step is allowed).
        # A sale is another matter: a sell slot covers the house on its way (the heat pump
        # runs in the cheap hours), and the sell price there may be the best of the day.
        if min(delivered, deficit) > max(1, p.soc_step) / 100 * p.capacity_kwh * p.eta + EPS:
            return None
    battery_export = max(0.0, delivered - deficit)
    if battery_export > EPS and h.sell <= 0:
        # no (or unknown) sell price: never a sale; up to one SoC step is grid rounding
        step_kwh = max(1, p.soc_step) / 100 * p.capacity_kwh * p.eta
        if battery_export > step_kwh + EPS:
            return None
        rounding += battery_export
        delivered -= battery_export
        battery_export = 0.0
    if battery_export > EPS and (strategy is Strategy.SELF_CONSUMPTION or not may_export or s1 < p.min_sell_soc
                                 or h.no_sell or (h.export_budget is not None and h.export_budget <= EPS)):
        return None
    if battery_export > EPS and reserve > 1e-9 and (s1 - p.house_floor) / 100 * p.capacity_kwh < reserve - 1e-9:
        return None  # keep energy for the house in the coming expensive hours
    if delta < 0 and s1 < p.house_floor and battery_export <= EPS:
        return None  # below the safe level the battery covers nothing but a sale
    if battery_export > EPS and deficit > EPS:
        # A sell slot discharges at its power (never below sell_min_power) until its floor; then
        # the battery stops covering the house, which buys for the rest of the hour. So a sale
        # while the house draws must last (almost) the whole hour - a small one is not doable.
        rate = min(p.sell_min_power_kw, p.max_discharge_kw, p.grid_export_kw + deficit / d) * d
        if delivered < rate * (1 - SELL_THEN_BUY_KWH / deficit) - 1e-6:
            return None
    if (grid_charge > EPS and p.max_grid_charge_price is not None
            and h.buy > p.max_grid_charge_price + 1e-9 and not h.charge_above_cap):
        return None
    if ev_blocked and delivered > base_deficit + EPS:
        return None

    net = total_load - h.pv + bus + rounding
    imp, exp = max(0.0, net), max(0.0, -net)
    penalty = 0.0
    if imp > p.grid_import_kw + 1e-9:
        penalty = INFEASIBLE * (imp - p.grid_import_kw)
    exp = min(exp, p.grid_export_kw * d)  # the rest is curtailed
    revenue = exp * h.sell if h.sell > 0 else 0.0  # negative price -> curtail
    wear = (-delta) * p.wear_cost if delta < 0 else 0.0
    return _Step(imp * h.buy - revenue + wear + penalty, imp, exp, grid_charge, battery_export)


def _mode(step: _Step) -> HourMode:
    if step.grid_charge > EPS:
        return HourMode.GRID_CHARGE
    if step.battery_export > EPS:
        return HourMode.SELL
    return HourMode.NORMAL


def optimize(
    hours: list[HourInput],
    soc_now: float,
    params: BatteryParams,
    strategy: Strategy = Strategy.SELF_CONSUMPTION,
    arbitrage: bool = False,
    terminal_price: float | None = None,
    grid_energy: bool = False,
    full_by: int | None = None,
) -> OptimizeResult:
    if not hours:
        return OptimizeResult([], 0.0, 0.0, strategy, arbitrage)
    p = params
    step = max(1, p.soc_step)
    lo, hi = p.min_soc, p.max_soc
    start_soc = int(round(min(hi, max(lo, soc_now))))
    # every % above TAPER_STRICT_FROM: the slow last % are planned without rounding.
    # start_soc is on the grid too, so idle (s1 == s0) is always a candidate in the first hour:
    # a running hour with only seconds left can't reach a neighbouring step, and an off-grid
    # start_soc then had no feasible move and no state to continue from at t=1 (KeyError).
    grid = sorted(set(range(lo, hi + 1, step)) | {hi, p.house_floor, start_soc}
                  | set(range(max(lo, TAPER_STRICT_FROM), hi + 1)))
    if terminal_price is None:
        terminal_price = min(h.buy for h in hours) * p.eta
    # terminal value: energy left in battery is worth something tomorrow
    def term(s: int) -> float:
        debt = SAFE_DEBT_COST * SAFE_DEBT_END_HOURS * max(0, p.house_floor - s) / 100 * p.capacity_kwh
        return -(s - lo) / 100 * p.capacity_kwh * terminal_price + debt

    def hold(s: int) -> float:
        return hold_cost(s, p)

    T = len(hours)
    reserve = expensive_reserve(hours, p)
    free = sell_free(hours, p)
    risk = pv_risk(hours, p)
    # State = (soc, holds grid energy, full charge FULL_*). The full state is only tracked when a
    # periodic full charge (BMS balancing) is required; otherwise it stays FULL_DONE.
    track_full = p.require_full
    start_full = FULL_DONE if (not track_full or start_soc >= hi) else FULL_NO

    def next_full(full: int, s0: int, s1: int, t: int, h: HourInput) -> int:
        if not track_full or full == FULL_DONE:
            return FULL_DONE
        # a due full charge counts only within the slot window (``full_by`` hours) - the 6 slots
        # must contain it, a 100 % later in the horizon is not written
        if s1 < hi or (full_by is not None and t >= full_by):
            return FULL_NO
        if s0 >= hi:  # the topping hour: a grid charge to max completes the last %
            cheap = p.max_grid_charge_price is None or h.buy <= p.max_grid_charge_price + 1e-9
            return FULL_DONE if full == FULL_TOPPING and cheap else FULL_NO
        return FULL_DONE if reaches_full(s0, p, 1.0) else FULL_TOPPING

    V: list[dict[tuple[int, bool, int], float]] = [dict() for _ in range(T + 1)]
    choice: list[dict[tuple[int, bool, int], tuple[int, bool, int, _Step]]] = [dict() for _ in range(T)]
    fulls = (FULL_NO, FULL_TOPPING, FULL_DONE) if track_full else (FULL_DONE,)
    for s_ in grid:
        for tainted in (False, True):
            for full in fulls:
                V[T][(s_, tainted, full)] = term(s_) + (0.0 if full == FULL_DONE else FULL_CHARGE_PENALTY)

    for t in range(T - 1, -1, -1):
        h = hours[t]
        states = grid if t > 0 else [start_soc]
        for s0 in states:
            for tainted in (False, True):
                if t == 0 and tainted != grid_energy:
                    continue
                for full in fulls:
                    if t == 0 and full != start_full:
                        continue
                    may_export = arbitrage or not tainted
                    best = None
                    for s1 in grid:
                        st = _transition(p, h, s0, s1, strategy, may_export, reserve[t], tainted, free[t])
                        if st is None:
                            continue
                        nt = tainted or st.grid_charge > EPS
                        if s1 <= lo:
                            nt = False
                        nf = next_full(full, s0, s1, t, h)
                        # hurdle (objective only): selling grid-charged energy must earn the margin
                        hurdle = p.arbitrage_min_margin * st.battery_export if tainted else 0.0
                        rk = risk_cost(risk[t + 1], max(0, s1 - p.house_floor) / 100 * p.capacity_kwh)
                        limit = (h.wear_extra * max(0, s0 - s1) / 100 * p.capacity_kwh
                                 + h.sell_extra * st.grid_export)
                        v = st.cost + hurdle + limit + hold(s1) + rk + V[t + 1][(s1, nt, nf)]
                        if best is None or v < best[0]:
                            best = (v, s1, nt, nf, st)
                    if best is None:  # should not happen: idle is always allowed unless limits
                        best = (INFEASIBLE, s0, tainted, full, _Step(INFEASIBLE, 0, 0, 0, 0))
                    V[t][(s0, tainted, full)] = best[0]
                    choice[t][(s0, tainted, full)] = (best[1], best[2], best[3], best[4])

    plan: list[HourPlan] = []
    s_, tainted, full = start_soc, grid_energy, start_full
    total = 0.0
    for t in range(T):
        s1, nt, nf, st = choice[t][(s_, tainted, full)]
        # the topping hour keeps charging to max (the SoC grid already shows it full)
        mode = HourMode.GRID_CHARGE if full == FULL_TOPPING and nf == FULL_DONE else _mode(st)
        plan.append(
            HourPlan(hours[t].start, s_, s1, mode, st.grid_import, st.grid_export,
                     st.grid_charge, st.battery_export, st.cost)
        )
        total += st.cost
        s_, tainted, full = s1, nt, nf
    notes = []
    if total >= INFEASIBLE:
        notes.append("grid_import_limit_exceeded")
    if track_full:
        notes.append("full_charge_planned" if full == FULL_DONE else "full_charge_not_possible_in_horizon")
    return OptimizeResult(plan, total, (s_ - lo) / 100 * p.capacity_kwh * terminal_price, strategy, arbitrage, notes)


MAX_WEAR_EXTRA = 4.0  # PLN/kWh: a cycle limit this does not keep is left unmet (house first)


def discharged_kwh(plan: list[HourPlan], capacity_kwh: float, day: date | None = None) -> float:
    """Battery-side kWh the plan takes out of the battery (on ``day`` only, if given)."""
    return sum(max(0, h.soc_start - h.soc_end) / 100 * capacity_kwh
               for h in plan if day is None or h.start.date() == day)


def cap_discharge(
    hours: list[HourInput], budgets: dict[date, float], capacity_kwh: float,
    run: Callable[[list[HourInput]], OptimizeResult],
) -> tuple[list[HourInput], OptimizeResult, bool]:
    """Keep the plan's discharge within ``budgets`` (battery-side kWh per calendar day).

    The limit is kept with a price, not a ban: each day over its budget gets the smallest extra
    wear cost (``HourInput.wear_extra``) that brings it within - so the cycles left go to the
    best-paid hours, and the house is still covered where the rules demand it.
    Returns (hours with the extra cost, the plan, all budgets kept).
    """
    tol = 0.02 * capacity_kwh
    res = run(hours)

    def over(r: OptimizeResult) -> list[date]:
        return [d for d in sorted(budgets) if discharged_kwh(r.hours, capacity_kwh, d) > max(0.0, budgets[d]) + tol]

    if not over(res):
        return hours, res, True
    extra = dict.fromkeys(budgets, 0.0)

    def priced() -> list[HourInput]:
        return [replace(h, wear_extra=extra.get(h.start.date(), 0.0)) for h in hours]

    for _ in range(2):  # a day's price shifts energy into its neighbour: look twice
        for d in over(res):
            lo, hi = extra[d], MAX_WEAR_EXTRA
            for _ in range(6):
                extra[d] = (lo + hi) / 2
                if d in over(run(priced())):
                    lo = extra[d]
                else:
                    hi = extra[d]
            extra[d] = hi
            res = run(priced())
        if not over(res):
            break
    return priced(), res, not over(res)


EXPORT_BUDGET_TOL = 0.02  # share of the capacity a month's sales may run over its PV budget (rounding)
MAX_SELL_EXTRA = 10.0  # PLN/kWh: above any sell price - what is still exported then is PV surplus

Month = tuple[int, int]  # (year, month)


def month_of(d: datetime) -> Month:
    return (d.year, d.month)


def exported_kwh(plan: list[HourPlan], month: Month | None = None) -> float:
    """kWh the plan sends to the grid (in ``month`` only, if given)."""
    return sum(h.grid_export for h in plan if month is None or month_of(h.start) == month)


def cap_export(
    hours: list[HourInput], room: dict[Month, float], capacity_kwh: float,
    run: Callable[[list[HourInput]], OptimizeResult], first: OptimizeResult | None = None,
) -> tuple[list[HourInput], OptimizeResult, bool]:
    """Keep the plan's export within what the PV produces in the calendar month.

    ``room``: kWh the month has left before the plan starts (PV produced less energy exported
    so far; negative = already oversold); a month left out starts at 0. The plan may export
    that plus the PV forecast of its own hours in the month.

    Kept with a price, as the cycle limit is: a month over its budget gets the smallest cost per
    exported kWh (``HourInput.sell_extra``) that brings it within - the worst-paid sales go first.
    ``first``: the plan of ``hours`` if already run.
    Returns (hours with the extra cost, the plan, all budgets kept).
    """
    budgets: dict[Month, float] = {}
    for h in hours:
        m = month_of(h.start)
        budgets[m] = budgets.get(m, room.get(m, 0.0)) + h.pv
    tol = EXPORT_BUDGET_TOL * capacity_kwh
    res = first if first is not None else run(hours)

    def over(r: OptimizeResult) -> list[Month]:
        return [m for m in sorted(budgets) if exported_kwh(r.hours, m) > max(0.0, budgets[m]) + tol]

    if not over(res):
        return hours, res, True
    extra = dict.fromkeys(budgets, 0.0)

    def priced() -> list[HourInput]:
        return [replace(h, sell_extra=extra[month_of(h.start)]) for h in hours]

    for m in over(res):
        lo, hi = 0.0, MAX_SELL_EXTRA
        for _ in range(8):
            extra[m] = (lo + hi) / 2
            if m in over(run(priced())):
                lo = extra[m]
            else:
                hi = extra[m]
        extra[m] = hi
        res = run(priced())
    return priced(), res, not over(res)


def simulate_baseline(hours: list[HourInput], soc_now: float, params: BatteryParams) -> float:
    """Plain self-consumption (no optimiser): charge from surplus, cover deficit to min SoC.

    Returns cost incl. wear minus terminal value — comparable with ``optimize`` totals.
    """
    p = params
    soc_kwh = soc_now / 100 * p.capacity_kwh
    lo_kwh, hi_kwh = p.min_soc / 100 * p.capacity_kwh, p.max_soc / 100 * p.capacity_kwh
    cost = 0.0
    for h in hours:
        net = h.load + h.ev - h.pv
        if net < 0:
            charge = min(-net * p.eta, hi_kwh - soc_kwh, p.max_charge_kw,
                         max_charge_kwh(soc_kwh / p.capacity_kwh * 100, p))
            soc_kwh += charge
            exp = min(p.grid_export_kw, -net - charge / p.eta)
            cost -= exp * h.sell if h.sell > 0 else 0.0
        else:
            need = h.load - h.pv if h.ev > 0 else net
            need = max(0.0, need)
            dis = min(need / p.eta, soc_kwh - lo_kwh, p.max_discharge_kw)
            soc_kwh -= dis
            cost += (net - dis * p.eta) * h.buy + dis * p.wear_cost
    terminal_price = min(h.buy for h in hours) * p.eta if hours else 0.0
    return cost - (soc_kwh - lo_kwh) * terminal_price
