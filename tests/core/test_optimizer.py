from datetime import datetime, timedelta

from core.compress import Setting, compress, hour_setting, simulate, to_day_plan
from core.diff import WriteGuard, WritePolicy, material_changes
from core.optimizer import (
    BatteryParams,
    HourInput,
    HourMode,
    Strategy,
    max_charge_kwh,
    optimize,
    simulate_baseline,
)
from core.plan import SlotMode
from core.planner import parse_fallback_plan

D0 = datetime(2026, 10, 5)  # Monday
P = BatteryParams(capacity_kwh=20, min_soc=10, max_soc=100, max_charge_kw=10, max_discharge_kw=10,
                  roundtrip_efficiency=0.9, wear_cost=0.05, grid_import_kw=17, grid_export_kw=12,
                  soc_step=5)


def day(buy, sell, pv=None, load=None, ev=None, allowed=None):
    n = len(buy)
    return [HourInput(D0 + timedelta(hours=i), (pv or [0] * n)[i], (load or [1] * n)[i],
                      (ev or [0] * n)[i], buy[i], sell[i], (allowed or [False] * n)[i])
            for i in range(n)]


G13_BUY = [0.6] * 7 + [1.0] * 6 + [0.6] * 3 + [1.4] * 5 + [0.6] * 3
FLAT_SELL = [0.3] * 24


def test_grid_charge_off_peak_for_peak_self_use():
    r = optimize(day(G13_BUY, FLAT_SELL), 10, P, Strategy.SELF_CONSUMPTION)
    assert any(h.mode is HourMode.GRID_CHARGE for h in r.hours[:7])
    assert all(h.battery_export < 0.06 for h in r.hours)
    assert r.total_cost < simulate_baseline(day(G13_BUY, FLAT_SELL), 10, P)


def test_trading_sells_into_price_spike_only_when_allowed():
    sell = [0.3] * 24
    sell[19] = 3.0
    hrs = day([0.6] * 24, sell)
    sc = optimize(hrs, 90, P, Strategy.SELF_CONSUMPTION)
    tr = optimize(hrs, 90, P, Strategy.MAX_GRID_TRADING)
    assert sc.hours[19].mode is not HourMode.SELL
    assert tr.hours[19].mode is HourMode.SELL
    assert tr.total_cost < sc.total_cost


def test_arbitrage_switch_blocks_selling_grid_energy():
    sell = [0.3] * 24
    sell[20] = 3.0
    hrs = day([0.5] * 24, sell)
    no_arb = optimize(hrs, 10, P, Strategy.MAX_GRID_TRADING, arbitrage=False)
    arb = optimize(hrs, 10, P, Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert arb.hours[20].battery_export > 1
    assert no_arb.hours[20].battery_export < 0.06


def test_battery_does_not_feed_ev_unless_allowed():
    ev = [0] * 24
    ev[18] = 10
    buy = [0.6] * 24
    buy[18] = 1.4
    hrs = day(buy, FLAT_SELL, ev=ev)
    r = optimize(hrs, 90, P, Strategy.SELF_CONSUMPTION)
    assert r.hours[18].soc_start - r.hours[18].soc_end <= 6  # only house load (1 kWh)
    allowed = [False] * 24
    allowed[18] = True
    r2 = optimize(day(buy, FLAT_SELL, ev=ev, allowed=allowed), 90, P)
    assert r2.hours[18].soc_start - r2.hours[18].soc_end > 30


def test_pv_surplus_charges_battery():
    pv = [0] * 9 + [6] * 6 + [0] * 9
    r = optimize(day([1.0] * 24, [0.1] * 24, pv=pv), 10, P)
    assert max(h.soc_end for h in r.hours) >= 80


def test_compress_to_six_valid_slots_and_cost_close():
    hrs = day(G13_BUY, FLAT_SELL, pv=[0] * 9 + [3] * 6 + [0] * 9)
    r = optimize(hrs, 30, P, Strategy.SELF_CONSUMPTION)
    segs, cost = compress(r.hours, hrs, 30, P)
    assert len(segs) == 6
    plan = to_day_plan(segs, hrs, P)
    assert plan.slots[0].start == 0
    assert any(s.mode is SlotMode.GRID_CHARGE for s in plan.slots)
    hourly_settings_cost = simulate(hrs, [s.setting for s in segs for _ in range(s.length)], 30, P)[0]
    assert hourly_settings_cost == cost
    assert cost <= simulate_baseline(hrs, 30, P) + 0.01


def test_write_guard():
    a = parse_fallback_plan("00:00 20 none; 05:00 80 grid_charge; 07:00 20; 13:00 20; 16:00 50 grid_charge; 21:00 20")
    b = parse_fallback_plan("00:00 22 none; 05:00 80 grid_charge; 07:00 20; 13:00 20; 16:00 50 grid_charge; 21:00 20")
    c = parse_fallback_plan("00:00 20 none; 05:00 80 grid_charge; 07:00 20; 13:00 20; 16:00 50 sell; 21:00 20")
    pol = WritePolicy(max_writes_per_day=2)
    assert material_changes(a, b, pol, D0) == []
    assert material_changes(a, c, pol, D0)[0] == "16:00:mode"
    rolled = parse_fallback_plan("03:00 20; 05:00 80 grid_charge; 07:00 20; 13:00 20; 16:00 50 grid_charge; 21:00 20")
    assert material_changes(a, rolled, pol, D0) == []  # same behaviour, different slot starts
    shifted = parse_fallback_plan("00:00 20; 05:15 80 grid_charge; 07:00 20; 13:00 20; 16:00 50 grid_charge; 21:00 20")
    assert material_changes(a, shifted, pol, D0) == []  # 15-min boundary shift is not material
    g = WriteGuard(pol)
    assert g.decide(a, c, D0)[0]
    g.record(D0)
    assert g.decide(a, c, D0 + timedelta(minutes=10))[1][0] == "min_interval"
    g.record(D0 + timedelta(hours=1))
    assert g.decide(a, c, D0 + timedelta(hours=3))[1][0] == "daily_write_limit"
    # the limit resets at midnight, not 24 h after the writes
    g.history = [D0 + timedelta(hours=22), D0 + timedelta(hours=23)]
    assert g.decide(a, c, D0 + timedelta(hours=25))[0]


def test_max_grid_charge_price_blocks_expensive_charging():
    from dataclasses import replace
    buy = [1.0] * 7 + [1.4] * 17  # cheapest hours cost 1.0
    hrs = day(buy, FLAT_SELL)
    free = optimize(hrs, 10, P, Strategy.SELF_CONSUMPTION)
    assert any(h.mode is HourMode.GRID_CHARGE for h in free.hours)
    capped = optimize(hrs, 10, replace(P, max_grid_charge_price=0.65), Strategy.SELF_CONSUMPTION)
    assert all(h.grid_charge < 0.06 for h in capped.hours)
    ok = optimize(hrs, 10, replace(P, max_grid_charge_price=1.0), Strategy.SELF_CONSUMPTION)
    assert all(h.grid_charge < 0.06 for h in ok.hours if h.start.hour >= 7)  # only at <= 1.0


def test_min_sell_soc_floor():
    from dataclasses import replace
    sell = [0.3] * 24
    sell[19] = 3.0
    hrs = day([0.6] * 24, sell)
    r = optimize(hrs, 60, replace(P, min_sell_soc=40, sell_min_power_kw=0), Strategy.MAX_GRID_TRADING)
    assert r.hours[19].mode is HourMode.SELL
    assert all(h.soc_end >= 40 for h in r.hours if h.battery_export > 0.06)
    segs, _ = compress(r.hours, hrs, 60, replace(P, min_sell_soc=40, sell_min_power_kw=0))
    plan = to_day_plan(segs, hrs, replace(P, min_sell_soc=40, sell_min_power_kw=0))
    assert all(s.soc >= 40 for s in plan.slots if s.mode is SlotMode.SELL)


def test_compress_never_grid_charges_above_price_cap():
    """Regression: an expensive 'normal' hour must not be merged into a grid-charge slot."""
    from dataclasses import replace

    cap = replace(P, max_grid_charge_price=0.65)
    # 20:00 is peak (1.45), the rest off-peak; alternate charge/sell to force many merges
    buy = [1.45, 1.45, 1.45] + [0.65] * 21
    sell = [2.0, 2.0, 0.3] + [0.8, 0.3] * 10 + [0.3]
    hrs = day(buy, sell)
    r = optimize(hrs, 70, cap, Strategy.MAX_GRID_TRADING, arbitrage=True)
    segs, _ = compress(r.hours, hrs, 70, cap)
    for s in segs:
        if s.setting.mode is HourMode.GRID_CHARGE:
            assert all(hrs[i].buy <= 0.65 for i in range(s.start, s.start + s.length)), s


def test_write_guard_min_gain():
    a = parse_fallback_plan("00:00 20 none; 05:00 80 grid_charge; 07:00 20; 13:00 20; 16:00 50 grid_charge; 21:00 20")
    c = parse_fallback_plan("00:00 20 none; 05:00 80 grid_charge; 07:00 20; 13:00 20; 16:00 50 sell; 21:00 20")
    g = WriteGuard(WritePolicy(min_gain=0.5))
    t = D0 + timedelta(hours=6)  # the change (16:00) is within 12 h
    assert g.decide(a, c, t, gain=0.2) == (False, ["gain_below_threshold", "0.20"])
    assert g.decide(a, c, t, gain=1.0)[0]
    assert g.decide(None, c, D0, gain=0.0)[0]  # nothing readable on the inverter -> write


def test_current_plan_cost_and_gain():
    from datetime import datetime as _dt

    from core.forecast.ev import EvForecast
    from core.planner import PlannerInputs, run_planner
    from core.tariff import G13Tariff
    now = _dt(2026, 10, 5, 14, 0)
    hours = [now + timedelta(hours=i) for i in range(36)]
    inp = PlannerInputs(now, 50, {h: (3.0 if 9 <= h.hour < 15 else 0.0) for h in hours}, [0.6] * 36,
                        [0.4] * 36, EvForecast([0.0] * 36, [], [False] * 36),
                        {h: (1.5 if h.hour in (18, 19) else 0.3) for h in hours}, G13Tariff(1.0, 1.4, 0.6))
    first = run_planner(inp, P, Strategy.MAX_GRID_TRADING, arbitrage=False)
    again = run_planner(inp, P, Strategy.MAX_GRID_TRADING, arbitrage=False, current=first.plan)
    assert abs(again.gain_vs_current) < 0.01  # re-planning onto itself gains nothing
    worse = parse_fallback_plan("00:00 10 none; 05:00 10; 07:00 10; 13:00 10; 16:00 10; 21:00 10")
    vs_worse = run_planner(inp, P, Strategy.MAX_GRID_TRADING, arbitrage=False, current=worse)
    assert vs_worse.gain_vs_current > 0.5
    # the inverter now runs the proposal: the stored result follows it without a new run
    vs_worse.evaluate_current(vs_worse.plan)
    assert abs(vs_worse.gain_vs_current) < 0.01
    assert vs_worse.current_slot_costs == vs_worse.slot_costs


def test_plan_violations():
    from dataclasses import replace

    from core.planner import plan_violations
    hrs = day(G13_BUY, FLAT_SELL)
    p = parse_fallback_plan("00:00 20; 05:00 80 grid_charge; 08:00 20; 13:00 20; 18:00 10 sell; 21:00 20")
    v = plan_violations(p, hrs, replace(P, max_grid_charge_price=0.65, min_sell_soc=20), Strategy.SELF_CONSUMPTION)
    assert v == ["grid_charge_above_price_cap", "sell_below_min_soc", "sell_in_self_consumption"]
    ok = parse_fallback_plan("00:00 20; 01:00 80 grid_charge; 06:00 20; 13:00 20; 18:00 20; 21:00 20")
    assert plan_violations(ok, hrs, replace(P, max_grid_charge_price=0.65), Strategy.SELF_CONSUMPTION) == []


def test_grid_charge_slot_never_covers_expensive_hour_even_if_battery_full():
    """Regression (user report): slot 15-17 'grid charge to 100%' covered the 16:00 peak hour.

    The forecast said the battery is full by 16:00, so no grid import was simulated - but if
    the forecast is off, the inverter charges at peak price. The cap is a hard rule.
    """
    from dataclasses import replace

    from core.compress import Setting, simulate
    cap = replace(P, max_grid_charge_price=0.65)
    hrs = day([0.65, 1.45], [0.3, 0.3], pv=[0, 2], load=[0, 0])
    full = simulate(hrs, [Setting(HourMode.GRID_CHARGE, 100)] * 2, 100, cap)[0]
    assert full > 5e3  # penalised although nothing is imported at 1.45
    ok = simulate(hrs, [Setting(HourMode.GRID_CHARGE, 100), Setting(HourMode.NORMAL, 100)], 100, cap)[0]
    assert ok < 1e3


def test_expensive_hour_battery_covers_house_down_to_min_soc():
    """Regression (user report): 17:00 at 1.45 PLN got floor 98% because the forecast load was
    tiny; a higher real load would be bought at peak while the energy was sold at 0.86 at 18:00.
    """
    from core.compress import Setting, hour_setting, stored_energy_value
    from core.optimizer import HourPlan
    hrs = day([0.65, 1.45, 1.45, 1.45], [0.5, 0.71, 0.86, 0.85], load=[0.2, 0.4, 0.5, 0.5])
    plan = [
        HourPlan(hrs[0].start, 90, 100, HourMode.GRID_CHARGE, 2, 0, 2, 0, 1.3),
        HourPlan(hrs[1].start, 100, 98, HourMode.NORMAL, 0, 0, 0, 0, 0),
        HourPlan(hrs[2].start, 98, 50, HourMode.SELL, 0, 9, 0, 9, -7),
        HourPlan(hrs[3].start, 50, 24, HourMode.SELL, 0, 4, 0, 4, -3),
    ]
    v = stored_energy_value(plan, hrs, 1, P)
    assert v < 1.45  # selling later earns 0.86 at most
    assert hour_setting(plan[1], hrs[1], v, P) == Setting(HourMode.NORMAL, P.min_soc)
    # cheap now, expensive later -> holding is right, keep the trajectory floor
    cheap = day([0.65, 0.65, 1.45], [0.3, 0.3, 0.3])
    hold = [HourPlan(cheap[0].start, 80, 80, HourMode.NORMAL, 0.2, 0, 0, 0, 0.1),
            HourPlan(cheap[1].start, 80, 80, HourMode.NORMAL, 0.2, 0, 0, 0, 0.1),
            HourPlan(cheap[2].start, 80, 60, HourMode.NORMAL, 0, 0, 0, 0, 0)]
    v2 = stored_energy_value(hold, cheap, 0, P)
    assert hour_setting(hold[0], cheap[0], v2, P) == Setting(HourMode.NORMAL, 80)


def test_battery_first_in_expensive_hours():
    """Regression (user report): 16-18 at 1.45 the battery was held at 98% and the house bought
    from the grid, to sell the energy at 18-20 for RCE 1.53-1.65. With battery-first on, the
    house runs on the battery in expensive hours and only the rest is sold.
    """
    from dataclasses import replace

    from core.compress import compress, to_day_plan
    buy = [0.65, 0.65] + [1.45] * 5 + [0.65] * 3
    sell = [0.6, 0.7, 0.9, 1.24, 1.53, 1.65, 1.41, 1.0, 0.9, 0.8]
    load = [1.0] * 10
    hrs = day(buy, sell, load=load)
    base = replace(P, max_soc=98, max_grid_charge_price=0.65, min_sell_soc=20)
    off = optimize(hrs, 98, base, Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert off.hours[2].grid_import > 0.5  # old behaviour: buys at 1.45 to sell later
    on_p = replace(base, battery_first_above=0.65)
    on = optimize(hrs, 98, on_p, Strategy.MAX_GRID_TRADING, arbitrage=True)
    for i in (2, 3):  # 16:00-18:00
        assert on.hours[i].grid_import < P.soc_step / 100 * P.capacity_kwh, on.hours[i]  # at most SoC-grid rounding
    assert any(h.battery_export > 1 for h in on.hours[4:6])  # still sells what is left
    segs, _ = compress(on.hours, hrs, 98, on_p)
    plan = to_day_plan(segs, hrs, on_p)
    for slot in plan.slots:
        if slot.start // 100 in (2, 3) and slot.mode.value == "none":
            assert slot.soc == on_p.min_soc


def test_battery_first_survives_slot_merging_and_replaces_bad_plan():
    """Regression (user report, 2nd): cheap 15:00 (hold 98% is right there) was merged with the
    expensive 16-18 into one 'normal 98%' slot, and the gain threshold kept the bad schedule.
    """
    from dataclasses import replace
    from datetime import datetime as _dt

    from core.forecast.ev import EvForecast
    from core.planner import PlannerInputs, plan_violations, run_planner
    from core.tariff import G13Tariff
    now = _dt(2026, 10, 12, 12, 0)  # Monday
    hours = [now + timedelta(hours=i) for i in range(36)]
    rce = {12: 0.58, 13: 0.61, 14: 0.65, 15: 0.72, 16: 0.9, 17: 1.24, 18: 1.53, 19: 1.65, 20: 1.41}
    sell = {h: rce.get(h.hour, 0.6) for h in hours[:12]}
    pv = {h: max(0.0, 2.0 - abs(h.hour - 12) * 0.5) for h in hours}
    inp = PlannerInputs(now, 30, pv, [0.6] * 36, [0.4] * 36, EvForecast([0.0] * 36, [], [False] * 36),
                        sell, G13Tariff(1.05, 1.45, 0.65), 36)
    p = replace(P, max_soc=98, max_grid_charge_price=0.65, min_sell_soc=20, soc_step=2,
                battery_first_above=0.65)
    r = run_planner(inp, p, Strategy.MAX_GRID_TRADING, True)
    for h in r.hours[4:6]:  # 16:00, 17:00
        slot = r.plan.active_slot(h.start)
        assert not (slot.mode.value == "none" and slot.soc > p.min_soc + 1), r.plan.as_list()
    bad = parse_fallback_plan("11:00 10; 14:00 98 grid_charge; 16:00 98; 18:00 20 sell; 00:00 98 grid_charge; 07:00 22 sell")
    assert "battery_held_in_expensive_hour" in plan_violations(bad, r.hours[:24], p, Strategy.MAX_GRID_TRADING)
    again = run_planner(inp, p, Strategy.MAX_GRID_TRADING, True, current=bad)
    # cost comparison does not protect a rule-breaking plan: it is replaced whatever the gain
    assert again.rules.fixes and not again.rules.worse


def test_reserve_for_expensive_hours_after_selling():
    """Regression (user report): sold down to 20% at 19:00 (RCE 1.65), then the heat pump bought
    at 20:00 for 1.4961. With battery-first, selling keeps the forecast need of the remaining
    expensive hours (+ margin).
    """
    from dataclasses import replace

    from core.optimizer import expensive_reserve
    buy = [0.63, 1.5, 1.5, 1.5, 0.63, 0.63]
    sell = [0.6, 1.53, 1.65, 1.41, 0.9, 0.8]
    load = [0.5, 0.5, 0.5, 3.0, 0.5, 0.5]  # heat pump at 20:00
    hrs = day(buy, sell, load=load)
    p = replace(P, max_soc=98, min_sell_soc=20, max_grid_charge_price=0.63,
                battery_first_above=0.63, reserve_margin=0.3)
    res = expensive_reserve(hrs, p)
    assert res[2] > 3.0 * 1.3  # after 19:00: 20:00 needs 3 kWh + 30 %
    assert res[3] > 3.0 * 1.3  # 20:00 itself: a sell slot drains in minutes
    assert res[4] == 0.0 and res[0] > res[2]
    r = optimize(hrs, 90, p, Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert r.hours[3].grid_import < P.soc_step / 100 * P.capacity_kwh, r.hours[3]  # 20:00 covered by the battery
    assert any(h.battery_export > 1 for h in r.hours[1:3])  # still sells the surplus
    assert r.hours[2].soc_end >= p.min_soc + res[2] / p.capacity_kwh * 100 - P.soc_step
    off = optimize(hrs, 90, replace(p, battery_first_above=None), Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert off.hours[3].grid_import > 1  # without the rule it sells everything and buys back


def test_sell_slots_not_merged_through_the_reserve():
    """Regression (user report, 2nd): sell 19:00 (floor 28%) and 20:00 (floor 20%) were merged
    into one 'sell to 20%' slot - the inverter would sell everything at 19:00 and the house would
    buy at 20:00. A sale followed by house import in the same expensive run is a hard rule.
    """
    from dataclasses import replace

    from core.compress import Setting, simulate
    hrs = day([1.5, 1.5, 0.63], [1.65, 1.41, 0.9], load=[0.5, 1.5, 0.5])
    p = replace(P, max_soc=98, min_sell_soc=20, battery_first_above=0.63, max_grid_charge_price=0.63)
    split = [Setting(HourMode.SELL, 30), Setting(HourMode.NORMAL, 10), Setting(HourMode.NORMAL, 10)]
    merged = [Setting(HourMode.SELL, 20), Setting(HourMode.SELL, 20), Setting(HourMode.NORMAL, 10)]
    assert simulate(hrs, merged, 60, p)[0] > 5e3  # sells to 20%, then buys at 1.5
    assert simulate(hrs, split, 60, p)[0] < 1e3


def test_sell_slot_floor_respects_reserve_regardless_of_forecast_soc():
    from dataclasses import replace

    from core.compress import Setting, simulate
    hrs = day([1.5, 1.5, 0.63], [1.65, 1.41, 0.9], load=[0.5, 3.0, 0.5])
    p = replace(P, max_soc=98, min_sell_soc=20, battery_first_above=0.63, max_grid_charge_price=0.63)
    # floor 20 % at 19:00 would leave nothing for the 3 kWh at 20:00 if the SoC were lower
    low_floor = [Setting(HourMode.SELL, 20), Setting(HourMode.NORMAL, 10), Setting(HourMode.NORMAL, 10)]
    assert simulate(hrs, low_floor, 98, p)[0] > 5e3
    ok_floor = [Setting(HourMode.SELL, 40), Setting(HourMode.NORMAL, 10), Setting(HourMode.NORMAL, 10)]
    assert simulate(hrs, ok_floor, 98, p)[0] < 1e3


def test_idle_sell_tail_becomes_normal_slot():
    """Regression (user report): the sell slot 20:00 ran all night at the floor (nothing to sell)
    and padding duplicated it - the inverter would sit in Export First the whole night."""
    from dataclasses import replace

    from core.compress import compress
    from core.optimizer import HourPlan
    buy = [1.5] * 3 + [0.63] * 9
    sell = [1.53, 1.65, 1.41] + [0.0] * 9
    hrs = day(buy, sell, load=[0.7] * 12)
    p = replace(P, min_soc=20, max_soc=98, min_sell_soc=20)
    plan = [HourPlan(hrs[0].start, 90, 64, HourMode.SELL, 0, 5, 0, 5, -8),
            HourPlan(hrs[1].start, 64, 26, HourMode.SELL, 0, 8, 0, 8, -12),
            HourPlan(hrs[2].start, 26, 20, HourMode.SELL, 0, 0.7, 0, 0.7, -0.8)] + [
            HourPlan(h.start, 20, 20, HourMode.NORMAL, 0.7, 0, 0, 0, 0.44) for h in hrs[3:]]
    segs, _ = compress(plan, hrs, 90, p, slots=6)
    for sg in segs:
        if sg.setting.mode is HourMode.SELL:
            assert sg.start + sg.length <= 3, segs  # no sell slot reaches into the night


def test_no_export_first_where_price_unknown():
    from core.compress import Setting, simulate
    hrs = day([0.63, 0.63], [0.9, 0.0])  # second hour: RCE not published yet
    assert simulate(hrs, [Setting(HourMode.SELL, 20)] * 2, 20, P)[0] > 5e3
    assert simulate(hrs, [Setting(HourMode.SELL, 20), Setting(HourMode.NORMAL, 20)], 20, P)[0] < 1e3


def test_sell_slot_at_full_power_hits_floor_and_house_buys():
    """Regression (user test on the inverter): sell 98 -> 95 % at full power exported the 3 % in
    minutes, then the house bought from the grid for the rest of the slot."""
    from dataclasses import replace

    from core.compress import Setting, simulate
    hrs = day([1.5, 0.63], [1.65, 0.9], load=[1.5, 0.5])
    p = replace(P, max_soc=98, min_sell_soc=20, battery_first_above=0.63, max_grid_charge_price=0.63)
    detail: list[dict] = []
    full = [Setting(HourMode.SELL, 95, 10.0), Setting(HourMode.NORMAL, 20)]
    cost, _ = simulate(hrs, full, 98, p, detail=detail)
    assert detail[0]["import"] > 1.0 and cost > 5e3  # hard rule: house on expensive grid


def test_sell_slot_power_spreads_the_sale_over_the_slot():
    from dataclasses import replace

    from core.compress import Segment, Setting, simulate, to_day_plan
    from core.plan import SlotMode
    hrs = day([1.5, 1.5, 0.63], [1.65, 1.6, 0.9], load=[1.0, 1.0, 0.5])
    p = replace(P, max_soc=98, min_sell_soc=20, battery_first_above=0.63, max_grid_charge_price=0.63,
                sell_min_power_kw=0)
    sts = [Setting(HourMode.SELL, 60), Setting(HourMode.SELL, 60), Setting(HourMode.NORMAL, 20)]
    detail: list[dict] = []
    powers: dict[int, float] = {}
    cost, _ = simulate(hrs, sts, 98, p, detail=detail, powers=powers)
    assert cost < 1e3 and detail[0]["import"] < 0.05 and detail[1]["import"] < 0.05
    assert 1.0 < powers[0] < 10.0  # not full power
    hrs7 = day([1.5, 1.5] + [0.63] * 5, [1.65, 1.6] + [0.9] * 5, load=[1.0, 1.0] + [0.5] * 5)
    segs = [Segment(0, 2, sts[0])] + [Segment(k, 1, sts[2]) for k in range(2, 7)]
    plan = to_day_plan(segs, hrs7, p, soc_now=98)
    assert plan.slots[0].mode is SlotMode.SELL and plan.slots[0].power == round(powers[0] * 10) * 100


def test_sell_export_capped_by_inverter_sell_limit():
    """The Deye 'max sell power' (5.39 kW) caps the export: a sell slot discharges at most
    house + limit, so the SoC falls slower than the slot power suggests."""
    from dataclasses import replace

    from core.compress import Setting, simulate
    hrs = day([0.63, 0.63], [1.0, 0.9], load=[1.0, 0.5])
    p = replace(P, max_soc=98, min_sell_soc=20, grid_export_kw=5.39)
    detail: list[dict] = []
    simulate(hrs, [Setting(HourMode.SELL, 20, 10.0), Setting(HourMode.NORMAL, 20)], 98, p, detail=detail)
    assert detail[0]["export"] <= 5.39 + 1e-6 and detail[0]["import"] < 0.05
    assert detail[0]["soc"] > 60  # ~6.4 kWh out of 20 kWh, not 10 kWh


def test_arbitrage_needs_min_margin():
    """Regression (user report): buy at 0.63 at 21:00, sell at RCE 0.93 at 22:00 - a full cycle
    for ~0.10 zl/kWh. With a 0.5 zl/kWh minimum margin this is not done; a big spread still is."""
    from dataclasses import replace
    buy = [0.63, 0.63, 0.63, 0.63]
    p = replace(P, min_soc=20, max_soc=98, min_sell_soc=20, wear_cost=0.1, max_grid_charge_price=0.63)
    small = day(buy, [0.6, 0.6, 0.93, 0.6], load=[0.5] * 4)
    r = optimize(small, 20, replace(p, arbitrage_min_margin=0.0), Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert any(h.battery_export > 1 for h in r.hours)
    r = optimize(small, 20, replace(p, arbitrage_min_margin=0.5), Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert all(h.battery_export < 0.5 for h in r.hours)
    big = day(buy, [0.6, 0.6, 1.8, 0.6], load=[0.5] * 4)
    r = optimize(big, 20, replace(p, arbitrage_min_margin=0.5), Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert any(h.battery_export > 1 for h in r.hours)


def test_sell_slot_never_exports_and_imports_in_one_hour():
    """Regression (user report): a sell slot at a cheap hour sold to its floor, then the house
    bought for the rest of the hour - selling and buying in the same slot makes no sense."""
    from dataclasses import replace

    from core.compress import Setting, simulate
    hrs = day([0.63, 0.63], [0.93, 0.8], load=[2.0, 0.5])
    p = replace(P, max_soc=98, min_sell_soc=20)
    detail: list[dict] = []
    cost, _ = simulate(hrs, [Setting(HourMode.SELL, 20, 10.0), Setting(HourMode.NORMAL, 20)], 26, p,
                       detail=detail)
    assert detail[0]["import"] > 0.05 and detail[0]["export"] > 0.05 and cost > 5e3


def test_cheap_night_charge_for_expensive_morning():
    """Regression (user report): no night charge at 0.63 for the 7-13 hours at 0.90 - SoC-grid
    rounding wasted up to a step every expensive hour and ate the ~0.10 zl/kWh margin."""
    from dataclasses import replace
    buy = [0.63] * 6 + [0.9048] * 6
    load = [0.3] * 6 + [0.25, 0.7, 0.3, 0.4, 1.2, 1.0]
    hrs = day(buy, [0.6] * 12, load=load)
    p = replace(P, min_soc=20, max_soc=98, soc_step=2, wear_cost=0.1, max_grid_charge_price=0.63,
                battery_first_above=0.63, arbitrage_min_margin=0.5)
    r = optimize(hrs, 20, p, Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert any(h.mode is HourMode.GRID_CHARGE for h in r.hours[:6])
    assert sum(h.grid_import for h in r.hours[6:]) < 1.5  # < half of the 3.85 kWh morning need


def test_adjacent_grid_charge_slots_are_joined():
    """Grid charge to 38 %, 40 %, 48 % in three slots becomes one grid-charge setting."""
    from dataclasses import replace

    from core.compress import compress
    from core.optimizer import HourPlan
    buy = [0.63] * 4 + [0.9] * 4
    hrs = day(buy, [0.5] * 8, load=[0.4] * 4 + [1.0] * 4)
    p = replace(P, min_soc=20, max_soc=98, soc_step=2, max_grid_charge_price=0.63)
    socs = [(30, 38), (38, 40), (40, 48), (48, 48), (48, 43), (43, 38), (38, 33), (33, 28)]
    plan = [HourPlan(hrs[i].start, a, b, HourMode.GRID_CHARGE if i < 3 else HourMode.NORMAL,
                     0, 0, 1 if i < 3 else 0, 0, 0) for i, (a, b) in enumerate(socs)]
    segs, _ = compress(plan, hrs, 30, p, window=8)
    charge = [s for s in segs if s.setting.mode is HourMode.GRID_CHARGE]
    assert len({s.setting for s in charge}) == 1 and charge[0].start == 0, segs  # one setting
    assert 30 < charge[0].setting.soc <= 48


def test_grid_energy_not_used_in_cheap_hours():
    """Regression (user report): energy charged from the grid fed the house at night (cheap
    hours) - a battery cycle to save the cheap price makes no sense; it waits for 7-13."""
    from dataclasses import replace

    from core.compress import Setting, simulate
    buy = [0.63] * 4 + [0.9048] * 4
    hrs = day(buy, [0.5] * 8, load=[0.6] * 8)
    p = replace(P, min_soc=20, max_soc=98, soc_step=2, max_grid_charge_price=0.63,
                battery_first_above=0.63)
    r = optimize(hrs, 40, p, Strategy.SELF_CONSUMPTION, grid_energy=True)
    assert all(h.soc_end >= 38 for h in r.hours[:4]), [h.soc_end for h in r.hours]
    free = optimize(hrs, 40, p, Strategy.SELF_CONSUMPTION, grid_energy=False)  # PV energy: free use
    assert sum(h.grid_import for h in free.hours[:4]) <= sum(h.grid_import for h in r.hours[:4])
    drain = [Setting(HourMode.NORMAL, 20)] * 8
    assert simulate(hrs, drain, 40, p, grid_energy=True)[0] > 5e3
    assert simulate(hrs, drain, 40, p, grid_energy=False)[0] < 1e3


def test_slots_keep_the_due_full_charge():
    """Regression (user report): the hourly optimum charged to 100 % at 13-16 (full charge due),
    but the 6 slots cut it to 44 % - the slot simulator did not know about the requirement."""
    from dataclasses import replace

    from core.compress import Setting, simulate
    hrs = day([0.63] * 3 + [1.5] * 3, [0.5] * 6, load=[0.5] * 6)
    p = replace(P, min_soc=20, max_soc=100, require_full=True, max_charge_kw=10)
    part = [Setting(HourMode.GRID_CHARGE, 44)] * 3 + [Setting(HourMode.NORMAL, 20)] * 3
    full = [Setting(HourMode.GRID_CHARGE, 100)] * 3 + [Setting(HourMode.NORMAL, 20)] * 3
    assert simulate(hrs, full, 30, p)[0] < simulate(hrs, part, 30, p)[0]
    assert simulate(hrs, part, 30, replace(p, require_full=False))[0] < 1e3


def test_cheap_hold_after_grid_charge_survives_slot_building():
    """Regression (user report): the optimum held the battery at night (grid energy waits for
    the morning) but the slot floor fell to min SoC, as the window had no later expensive
    hour - the slot plan then broke the grid-energy rule and was never written."""
    from dataclasses import replace

    from core.compress import compress
    from core.optimizer import HourPlan
    buy = [0.63] * 3 + [1.5] * 3 + [0.63] * 4
    hrs = day(buy, [0.5] * 10, load=[0.5] * 10)
    p = replace(P, min_soc=20, max_soc=98, soc_step=2, max_grid_charge_price=0.63,
                battery_first_above=0.63)
    socs = [(30, 60), (60, 90), (90, 90), (90, 87), (87, 84), (84, 81)] + [(81, 81)] * 4
    plan = [HourPlan(hrs[i].start, a, b, HourMode.GRID_CHARGE if i < 2 else HourMode.NORMAL,
                     0, 0, 1 if i < 2 else 0, 0, 0) for i, (a, b) in enumerate(socs)]
    segs, cost = compress(plan, hrs, 30, p, window=10)
    assert cost < 1e3, segs
    night = [s for s in segs if s.start >= 6]
    assert night and all(s.setting.soc >= 78 for s in night), segs


def test_full_charge_must_fall_within_the_slot_window():
    """Regression (user report): the optimum put the due 100 % at night (beyond the 18 h slot
    window); the slots could not contain it and the plan was rejected with a penalty."""
    from dataclasses import replace
    buy = [0.63] * 2 + [1.5] * 4 + [0.63] * 6
    hrs = day(buy, [0.6] * 12, load=[0.5] * 12)
    p = replace(P, min_soc=20, max_soc=100, require_full=True, soc_step=2, max_grid_charge_price=0.63)
    r = optimize(hrs, 80, p, Strategy.SELF_CONSUMPTION, full_by=6)
    assert max(h.soc_end for h in r.hours[:6]) == 100


def test_charge_just_before_the_expensive_hours():
    # flat cheap night, expensive morning: charge in the last cheap hours, not at once
    buy = [0.6] * 8 + [1.4] * 6
    hrs = day(buy, [0.3] * 14, load=[0.3] * 8 + [2] * 6)
    r = optimize(hrs, 10, P, Strategy.SELF_CONSUMPTION)
    charged = [i for i, h in enumerate(r.hours) if h.mode is HourMode.GRID_CHARGE]
    assert charged and min(charged) >= 6
    assert r.hours[7].soc_end > 50


def test_due_full_charge_reached_just_before_the_sale():
    buy = [0.6] * 10 + [1.0] * 2
    sell = [0.3] * 10 + [2.0] * 2
    p = BatteryParams(**{**P.__dict__, "require_full": True})
    r = optimize(day(buy, sell), 30, p, Strategy.MAX_GRID_TRADING, arbitrage=True)
    full = [i for i, h in enumerate(r.hours) if h.soc_end >= 100]
    assert full and min(full) == 9  # 100 % in the last hour before the sale, not overnight


def test_slots_hold_overnight_and_charge_late():
    # battery already at 80 %, full charge due before the 07-08 sale: hold overnight, top up at 06
    buy = [1.4] + [0.6] * 10 + [0.9] * 7
    sell = [0.3] * 11 + [1.35] * 2 + [0.7] * 5
    hrs = day(buy, sell, load=[0.4] * 18)
    p = BatteryParams(**{**P.__dict__, "min_soc": 20, "soc_step": 2, "max_grid_charge_price": 0.65,
                         "battery_first_above": 0.7, "require_full": True, "sell_min_power_kw": 0})
    r = optimize(hrs, 80, p, Strategy.MAX_GRID_TRADING, arbitrage=True, grid_energy=True, full_by=18)
    segs, cost = compress(r.hours, hrs, 80, p, window=18, grid_energy=True)
    plan = to_day_plan(segs, hrs, p, soc_now=80)
    charge = [s for s in plan.slots if s.mode is SlotMode.GRID_CHARGE]
    assert charge and min(s.start for s in charge) >= 500
    assert cost < 100  # no hard-rule / full-charge penalty


def test_charge_taper_matches_the_measured_bms_curve():
    p = BatteryParams(capacity_kwh=26.25, max_charge_kw=8)
    pct = p.capacity_kwh / 100
    assert 18 < max_charge_kwh(80, p) / pct < 20  # 80 -> 100 % does not fit in one hour
    assert 0.9 < max_charge_kwh(99, p) / pct <= 1.0  # the last % takes ~30 min
    assert abs(max_charge_kwh(99, p, hours=0.5) / pct - 0.95) < 0.05


def test_full_charge_starts_early_enough_for_the_taper():
    buy = [0.6] * 8 + [1.0] * 2
    sell = [0.3] * 8 + [2.0] * 2
    p = BatteryParams(**{**P.__dict__, "capacity_kwh": 26.25, "max_charge_kw": 8, "soc_step": 2,
                         "require_full": True})
    r = optimize(day(buy, sell), 80, p, Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert r.hours[7].soc_end == 100
    assert r.hours[6].soc_end < 100 and r.hours[6].mode is HourMode.GRID_CHARGE  # starts an hour earlier


def test_writes_are_paced_over_the_day():
    a = parse_fallback_plan("00:00 20; 05:00 80 grid_charge; 07:00 20; 13:00 20; 16:00 50 grid_charge; 21:00 20")
    c = parse_fallback_plan("00:00 20 none; 05:00 80 grid_charge; 07:00 50 sell; 13:00 20; 16:00 50 grid_charge; 21:00 20")
    g = WriteGuard(WritePolicy(max_writes_per_day=6))
    night = D0 + timedelta(hours=2)
    g.history = [D0 + timedelta(minutes=3)]
    # 02:00: budget 1 + ceil(5 * 2/24) = 2 -> one more small write allowed, then paced
    assert g.decide(a, c, night, gain=1.0)[0]
    g.record(night)
    assert g.decide(a, c, night + timedelta(hours=1), gain=1.0)[1][0] == "write_budget_paced"
    assert g.decide(a, c, night + timedelta(hours=1), gain=3.0)[0]  # large gain: urgent
    assert g.decide(a, c, night + timedelta(hours=1), gain=None)[0]  # unknown gain (backup plan)
    assert g.decide(a, c, D0 + timedelta(hours=7), gain=1.0)[0]  # by 07:00 the budget is 3


def test_sell_slot_power_never_below_the_house_peak():
    # Export First caps all battery output at the slot power: a kettle + oven above it would
    # come from the grid, so the sale is not spread below sell_min_power_kw
    from dataclasses import replace

    from core.compress import Setting, simulate
    hrs = day([1.5, 1.5, 0.63], [1.65, 1.6, 0.9], load=[1.0, 1.0, 0.5])
    p = replace(P, max_soc=98, min_sell_soc=20, sell_min_power_kw=6.0)
    powers: dict[int, float] = {}
    simulate(hrs, [Setting(HourMode.SELL, 60)] * 2 + [Setting(HourMode.NORMAL, 20)], 98, p, powers=powers)
    assert powers[0] >= 6.0


def test_same_behaviour_ignores_power_and_spots_a_stale_flag():
    from core.plan import same_behaviour
    a = parse_fallback_plan("10:00 20; 13:00 100 grid_charge; 16:00 20; 18:00 46 sell; 20:00 24 sell; 21:00 24")
    b = parse_fallback_plan("10:00 20; 13:00 100 grid_charge; 16:00 20; 18:00 46 sell; 20:00 24 sell; 21:00 24", 6000)
    mixed = parse_fallback_plan("10:00 20 sell; 13:00 100 grid_charge; 16:00 20; 18:00 46 sell; 20:00 24 sell; 21:00 24")
    assert same_behaviour(a, b)
    assert not same_behaviour(a, mixed)


def test_slot_costs_sum_the_hours_of_each_slot():
    from core.planner import slot_costs
    plan = parse_fallback_plan("00:00 20; 02:00 80 grid_charge; 04:00 20; 13:00 20; 16:00 50 sell; 21:00 20")
    hrs = day([0.6] * 5, [0.3] * 5)
    detail = [{"cost": c} for c in (1.0, 2.0, 3.0, 4.0, -1.5)]
    assert slot_costs(plan, hrs, detail) == [3.0, 7.0, -1.5, None, None, None]


def test_pv_trust_charges_overnight_for_a_morning_the_forecast_says_is_sunny():
    # cheap night, expensive morning; the forecast PV covers the house - with 50 % trust the
    # battery is charged at night for the morning instead of relying on the sun
    buy = [0.63] * 6 + [0.9] * 6
    sell = [0.3] * 12
    load = [0.4] * 6 + [1.5] * 6
    pv = [0] * 6 + [0.5, 1.5, 2.0, 2.0, 2.0, 1.5]
    hrs = day(buy, sell, pv=pv, load=load)
    base = dict(P.__dict__, min_soc=20, battery_first_above=0.63, max_grid_charge_price=0.63, soc_step=2)
    trust = optimize(hrs, 22, BatteryParams(**{**base, "pv_trust": 0.5}), Strategy.SELF_CONSUMPTION)
    full = optimize(hrs, 22, BatteryParams(**{**base, "pv_trust": 1.0}), Strategy.SELF_CONSUMPTION)
    assert trust.hours[5].soc_end > full.hours[5].soc_end + 10  # charged before 06:00
    assert any(h.mode is HourMode.GRID_CHARGE for h in trust.hours[:6])


def test_force_sell_price_lifts_the_house_reserve():
    """Above the forced-sell price the battery exports past the reserve: at 2.60 zl/kWh the sale
    beats saving a 1.50 zl purchase, so the house buys from the grid instead.
    """
    from dataclasses import replace
    buy = [0.63, 1.5, 1.5, 1.5, 0.63, 0.63]
    sell = [0.6, 1.53, 2.60, 1.41, 0.9, 0.8]  # spike at 19:00
    load = [0.5, 0.5, 0.5, 8.0, 0.5, 0.5]  # heat pump at 20:00 needs the reserve
    hrs = day(buy, sell, load=load)
    p = replace(P, max_soc=98, min_sell_soc=20, max_grid_charge_price=0.63,
                battery_first_above=0.63, reserve_margin=0.3)
    held = optimize(hrs, 90, p, Strategy.MAX_GRID_TRADING, arbitrage=True)
    forced = optimize(hrs, 90, replace(p, force_sell_above=2.0), Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert forced.hours[2].battery_export > held.hours[2].battery_export + 1
    assert forced.hours[2].soc_end < held.hours[2].soc_end  # sells deeper into the reserve
    assert forced.hours[3].grid_import > 1  # the house then buys at the expensive price
    assert held.hours[3].grid_import < 1  # without it the battery still covers the house


def test_without_force_sell_a_price_spike_does_not_break_the_reserve():
    from dataclasses import replace

    from core.optimizer import expensive_reserve
    buy = [0.63, 1.5, 1.5, 1.5, 0.63, 0.63]
    sell = [0.6, 1.53, 9.99, 1.41, 0.9, 0.8]
    load = [0.5, 0.5, 0.5, 8.0, 0.5, 0.5]
    hrs = day(buy, sell, load=load)
    p = replace(P, max_soc=98, min_sell_soc=20, max_grid_charge_price=0.63,
                battery_first_above=0.63, reserve_margin=0.3)
    assert p.force_sell_above is None  # off by default
    res = expensive_reserve(hrs, p)
    assert res[1] > res[2] > 8.0  # 18:00 also holds back for 19:00 and 20:00
    r = optimize(hrs, 90, p, Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert r.hours[3].grid_import < 1
    freed = expensive_reserve(hrs, replace(p, force_sell_above=2.0))
    assert freed[2] == 0.0  # the spike hour may monetise the reserve
    # earlier hours still reserve for 20:00 - they are not at a spike - but no longer for the
    # spike hour's own load, which will run on the grid
    assert 8.0 < freed[1] < res[1]


def test_force_sell_never_goes_below_min_sell_soc():
    from dataclasses import replace
    hrs = day([1.5] * 4, [9.99] * 4, load=[0.5] * 4)
    p = replace(P, min_sell_soc=30, battery_first_above=0.63, force_sell_above=1.0)
    r = optimize(hrs, 90, p, Strategy.MAX_GRID_TRADING, arbitrage=True)
    assert min(h.soc_end for h in r.hours) >= 30


def test_no_sale_the_inverter_cannot_make():
    """Regression (live, 2026-10-22 14:03): the plan sold 0.78 kWh at 17:00 and 0.81 kWh at
    20:00. A sell slot discharges at >= sell_min_power (6 kW) until its floor, then the house
    buys for the rest of the hour - such a sale breaks the sell-then-buy rule, and repairing it
    reshaped the slots (the 14-15 grid charge vanished into a sell slot)."""
    from dataclasses import replace
    sell = [0.3] * 24
    sell[19] = 3.0
    hrs = day([0.6] * 24, sell)  # house draws 1 kWh every hour
    p = replace(P, min_sell_soc=40, sell_min_power_kw=6)
    r = optimize(hrs, 60, p, Strategy.MAX_GRID_TRADING)  # 4 kWh above the floor: < 6 kW for an hour
    assert r.hours[19].mode is not HourMode.SELL
    r = optimize(hrs, 80, p, Strategy.MAX_GRID_TRADING)  # 8 kWh: a full hour at 6 kW fits
    assert r.hours[19].mode is HourMode.SELL and r.hours[19].battery_export > 5


# learned on the Deye (6, 7, 15 Oct): 99 -> 100 % took up to 75 min
LEARNED_TAPER = ((90, 6.3), (95, 2.95), (98, 1.58), (99, 0.21))


def test_the_slow_last_percent_is_never_rounded_away():
    """Regression (22 Oct): 99 % at 15:15, the expensive hours from 16:00. The plan expected
    100 % by 16:00 - half a 2 % SoC step of rounding hid the whole ~75 min last % - and the
    full charge stopped at 99 %."""
    from dataclasses import replace
    p = replace(P, capacity_kwh=26.25, min_soc=20, max_charge_kw=10, soc_step=2, require_full=True,
                max_grid_charge_price=0.63, charge_taper=LEARNED_TAPER)
    one = [Setting(HourMode.GRID_CHARGE, 100), Setting(HourMode.NORMAL, 20)]
    viol: list[str] = []
    simulate(day([0.63, 1.5], [0.3, 1.4]), one, 98, p, violations=viol)
    assert "full_charge_missing" in viol  # 98 -> 99.7 % in the hour: not full
    # the optimiser: from 98 % with one cheap hour left the 100 % is not possible today
    r = optimize(day([0.63] + [1.5] * 5, [0.3] + [1.4] * 5), 98, p, Strategy.SELF_CONSUMPTION, full_by=6)
    assert "full_charge_not_possible_in_horizon" in r.notes


def test_full_charge_tops_up_over_two_cheap_hours():
    """The last % takes over an hour: the plan grid-charges to 100 % in two cheap hours before the
    expensive ones, and the inverter simulation really reaches 100 %."""
    from dataclasses import replace
    p = replace(P, capacity_kwh=26.25, min_soc=20, max_charge_kw=10, soc_step=2, require_full=True,
                max_grid_charge_price=0.63, charge_taper=LEARNED_TAPER)
    buy = [0.63] * 4 + [1.5] * 4
    hrs = day(buy, [0.3] * 4 + [1.4] * 4, load=[0.5] * 8)
    r = optimize(hrs, 80, p, Strategy.SELF_CONSUMPTION, full_by=8)
    assert "full_charge_planned" in r.notes
    charge = [i for i, h in enumerate(r.hours) if h.mode is HourMode.GRID_CHARGE]
    assert charge and max(charge) == 3 and len(charge) >= 2  # topping hour right before 16:00
    assert r.hours[3].soc_end == 100
    viol: list[str] = []
    _, traj = simulate(hrs, [hour_setting(h) for h in r.hours], 80, p, violations=viol)
    assert max(traj[:4]) > 99.95 and "full_charge_missing" not in viol



def _safe(**kw):
    from dataclasses import replace
    return replace(P, **{"soc_step": 2, "min_sell_soc": 22, "sell_min_power_kw": 0, "safe_soc": 40, **kw})


def test_safe_level_house_never_drains_below_it():
    # expensive evening, nothing to sell: without the safe level the battery covers it to min SoC
    hrs = day(G13_BUY, [0.0] * 24)
    off = optimize(hrs, 60, _safe(safe_soc=0), Strategy.MAX_GRID_TRADING)
    on = optimize(hrs, 60, _safe(), Strategy.MAX_GRID_TRADING)
    assert min(h.soc_end for h in off.hours) < 40
    assert all(h.soc_end >= 40 for h in on.hours)


def test_safe_level_sale_dips_below_and_battery_comes_back():
    sell = [0.3] * 24
    sell[19] = 3.0
    hrs = day(G13_BUY, sell)
    p = _safe()
    r = optimize(hrs, 60, p, Strategy.MAX_GRID_TRADING)
    assert r.hours[19].mode is HourMode.SELL
    assert r.hours[19].soc_end < 40  # the spike is worth the dip
    assert all(h.soc_end >= 22 for h in r.hours)
    for h in r.hours:  # below the safe level only a sale discharges the battery
        if h.soc_end < h.soc_start and h.soc_end < 40:
            assert h.mode is HourMode.SELL
    assert r.hours[-1].soc_end >= 40  # refilled in the cheap night hours
    segs, _ = compress(r.hours, hrs, 60, p)
    plan = to_day_plan(segs, hrs, p)
    assert any(s.mode is SlotMode.SELL and 22 <= s.soc < 40 for s in plan.slots)
    _, traj = simulate(hrs, [s.setting for s in segs for _ in range(s.length)], 60, p)
    assert traj[-1] >= 40 - 1


def test_safe_level_is_kept_by_charging_not_by_slot_floors():
    # cheap afternoon before an expensive evening: the plan charges so the evening ends at the
    # safe level, but the slots that use the battery keep the low floor (backup without grid)
    from dataclasses import replace
    buy = [0.6] * 15 + [1.4] * 6 + [0.6] * 3
    hrs = day(buy, [0.0] * 24, load=[0.5] * 15 + [1.5] * 6 + [0.5] * 3)
    p = replace(_safe(), battery_first_above=0.6)
    r = optimize(hrs, 40, p, Strategy.SELF_CONSUMPTION)
    assert any(h.mode is HourMode.GRID_CHARGE for h in r.hours[:15])
    assert all(h.soc_end >= 40 for h in r.hours)
    segs, _ = compress(r.hours, hrs, 40, p)
    use = [s for s in segs if s.setting.mode is HourMode.NORMAL
           and any(r.hours[k].soc_end < r.hours[k].soc_start for k in range(s.start, s.start + s.length))]
    assert use and all(s.setting.soc == p.min_soc for s in use)
    _, traj = simulate(hrs, [s.setting for s in segs for _ in range(s.length)], 40, p)
    assert min(traj[15:21]) >= 40 - 2


def test_safe_level_small_spread_does_not_dip():
    # a sale worth little does not pay for staying below the safe level until the night
    sell = [0.3] * 24
    sell[17] = 0.75
    hrs = day([0.6] * 24, sell)
    r = optimize(hrs, 40, _safe(), Strategy.MAX_GRID_TRADING)
    assert all(h.soc_end >= 40 for h in r.hours)


LIVE_1110 = BatteryParams(capacity_kwh=26.25, min_soc=20, max_soc=98, max_charge_kw=8, max_discharge_kw=10,
                          roundtrip_efficiency=0.9, wear_cost=0.1, soc_step=2, max_grid_charge_price=0.6257,
                          min_sell_soc=20, safe_soc=40, pv_trust=0.5, battery_first_above=0.6257,
                          reserve_margin=0.3, arbitrage_min_margin=0.5, sell_min_power_kw=6.0)
# 10 Nov 2026 from 12:00: buy, RCE, house + heat pump (it runs in the cheap hours 13-16)
BUY_1110 = [0.9048] + [0.6257] * 3 + [1.4961] * 5 + [0.6257] * 3
SELL_1110 = [3.6, 3.89, 4.5, 4.39, 3.4, 3.18, 2.62, 2.65, 2.61, 1.55, 1.29, 1.03]
LOAD_1110 = [0.77, 3.94, 2.17, 2.72, 1.69, 1.08, 1.03, 0.93, 1.14, 1.59, 0.78, 0.55]


def test_grid_energy_is_sold_in_a_cheap_hour_while_the_house_draws():
    """Live, 10 Nov 2026: RCE 4.50 at 14:00, buying at 0.63 - and no sale, because the battery
    held grid energy and the heat pump drew 2 kWh in that cheap hour ("grid energy waits for
    the expensive hours"). That rule is about cycling for the house, not about a sale."""
    hrs = day(BUY_1110, SELL_1110, load=LOAD_1110)
    r = optimize(hrs, 48, LIVE_1110, Strategy.MAX_GRID_TRADING, arbitrage=True, grid_energy=True)
    assert r.hours[2].mode is HourMode.SELL and r.hours[2].battery_export > 5
    settings = [hour_setting(h, i, None, LIVE_1110) for h, i in zip(r.hours, hrs)]
    issues: list[str] = []
    simulate(hrs, settings, 48, LIVE_1110, grid_energy=True, violations=issues)
    assert not [v for v in issues if "grid_energy_used_in_cheap_hour" in v], issues
    # for the house alone the grid energy still waits
    quiet = day(BUY_1110, [0.3] * 12, load=LOAD_1110)
    q = optimize(quiet, 48, LIVE_1110, Strategy.MAX_GRID_TRADING, arbitrage=True, grid_energy=True)
    assert all(h.soc_end >= h.soc_start - 2 for h in q.hours[1:4])


def test_reserve_yields_to_a_sell_price_above_the_expensive_purchase():
    """With ``reserve_price_margin`` the reserve is sold when the sale beats the purchases it
    would save by the margin (3.40 against 1.50), and kept when it does not (1.60)."""
    from dataclasses import replace

    from core.optimizer import expensive_reserve, sell_free
    hrs = day(BUY_1110, SELL_1110, load=LOAD_1110)
    p = replace(LIVE_1110, reserve_price_margin=0.3)
    assert expensive_reserve(hrs, LIVE_1110)[4] > 0  # off by default
    free = sell_free(hrs, p)  # 13:00 and 14:00 have no expensive hour next: nothing to free
    assert free[0] and all(free[3:9]) and expensive_reserve(hrs, p)[4] == 0.0
    r = optimize(hrs, 48, p, Strategy.MAX_GRID_TRADING, arbitrage=True, grid_energy=True)
    held = optimize(hrs, 48, LIVE_1110, Strategy.MAX_GRID_TRADING, arbitrage=True, grid_energy=True)
    assert r.total_cost - r.terminal_value < held.total_cost - held.terminal_value - 10
    assert min(h.soc_end for h in r.hours[4:9]) <= 22  # the afternoon peak sells to the floor
    low = day(BUY_1110, [1.6] * 12, load=LOAD_1110)
    assert not any(sell_free(low, p)[4:9]) and expensive_reserve(low, p)[4] > 0
    # the simulator agrees: the house buying after such a sale breaks no rule
    settings = [hour_setting(h, i, None, p) for h, i in zip(r.hours, hrs)]
    issues: list[str] = []
    simulate(hrs, settings, 48, p, grid_energy=True, violations=issues)
    assert not [v for v in issues if "house_buys_after_sale" in v or "sell_below_reserve" in v], issues


def test_charging_above_the_price_cap_only_for_a_published_sale():
    from dataclasses import replace

    from core.optimizer import charge_for_sale
    hrs = day(BUY_1110, SELL_1110, load=LOAD_1110)
    p = replace(LIVE_1110, reserve_price_margin=0.3)
    marked = charge_for_sale(hrs, [True] * 12, p)
    # 12:00 (0.90, sale at 4.50 ahead) and the afternoon peak up to 19:00 (1.50, 2.61 at 20:00);
    # not 20:00 itself: 1.55 at 21:00 does not pay for a purchase at 1.50
    assert [h.start.hour for h in marked if h.charge_above_cap] == [0, 4, 5, 6, 7]
    assert not any(h.charge_above_cap for h in charge_for_sale(hrs, [False] * 12, p))  # estimates
    plain = optimize(hrs, 48, p, Strategy.MAX_GRID_TRADING, arbitrage=True, grid_energy=True)
    r = optimize(marked, 48, p, Strategy.MAX_GRID_TRADING, arbitrage=True, grid_energy=True)
    assert plain.hours[0].mode is not HourMode.GRID_CHARGE
    assert r.hours[0].mode is HourMode.GRID_CHARGE
    assert r.total_cost - r.terminal_value < plain.total_cost - plain.terminal_value - 3
    settings = [hour_setting(h, i, None, p) for h, i in zip(r.hours, marked)]
    issues: list[str] = []
    simulate(marked, settings, 48, p, grid_energy=True, violations=issues)
    assert not [v for v in issues if "grid_charge_above_price_cap" in v], issues


def test_cycle_limit_keeps_the_best_paid_sales():
    """10 Nov 2026 again: without a limit the plan turns the battery over ~1.4 times in 12 h. With
    one cycle a day it still sells at the best prices (4.50 at 14:00), not at the worst."""
    from dataclasses import replace

    from core.optimizer import cap_discharge, charge_for_sale, discharged_kwh
    p = replace(LIVE_1110, reserve_price_margin=0.3)
    hrs = charge_for_sale(day(BUY_1110, SELL_1110, load=LOAD_1110), [True] * 12, p)

    def run(hs):
        return optimize(hs, 48, p, Strategy.MAX_GRID_TRADING, arbitrage=True, grid_energy=True)

    free = run(hrs)
    assert discharged_kwh(free.hours, p.capacity_kwh) > 1.3 * p.capacity_kwh
    same, r, kept = cap_discharge(hrs, {D0.date(): 5 * p.capacity_kwh}, p.capacity_kwh, run)
    assert same is hrs and kept and r.total_cost == free.total_cost  # a limit that does not bind
    priced, r, kept = cap_discharge(hrs, {D0.date(): p.capacity_kwh}, p.capacity_kwh, run)
    assert kept and discharged_kwh(r.hours, p.capacity_kwh, D0.date()) <= 1.02 * p.capacity_kwh
    assert priced[0].wear_extra > 0
    assert r.hours[2].mode is HourMode.SELL  # 14:00, the best price of the day
    assert r.total_cost > free.total_cost  # the limit costs money, and the report shows it
    assert r.total_cost - r.terminal_value < -20  # yet most of the gain stays


def test_sell_within_pv_keeps_the_month_and_the_best_paid_sales():
    """10 Nov 2026 with "sell no more than the PV produced": with plenty of room in the month the
    plan is untouched; with 10 kWh left the export stops there and goes to the best price; with
    none left (and no PV in the horizon) nothing is sold."""
    from dataclasses import replace

    from core.optimizer import cap_export, charge_for_sale, exported_kwh
    p = replace(LIVE_1110, reserve_price_margin=0.3)
    hrs = charge_for_sale(day(BUY_1110, SELL_1110, load=LOAD_1110), [True] * 12, p)
    month = (D0.year, D0.month)

    def run(hs):
        return optimize(hs, 48, p, Strategy.MAX_GRID_TRADING, arbitrage=True, grid_energy=True)

    free = run(hrs)
    assert exported_kwh(free.hours) > 20
    same, r, kept = cap_export(hrs, {month: 500.0}, p.capacity_kwh, run)
    assert same is hrs and kept and r.total_cost == free.total_cost
    priced, r, kept = cap_export(hrs, {month: 10.0}, p.capacity_kwh, run)
    assert kept and 5 < exported_kwh(r.hours, month) <= 10 + 0.02 * p.capacity_kwh
    assert priced[0].sell_extra > 0
    assert r.hours[2].mode is HourMode.SELL  # 14:00, the best price of the day
    assert r.total_cost > free.total_cost
    _, r, kept = cap_export(hrs, {month: -3.0}, p.capacity_kwh, run)  # oversold already
    assert kept and exported_kwh(r.hours) <= 0.02 * p.capacity_kwh
    # the PV forecast of the planned hours counts: its surplus is always within the limit
    sunny = [replace(h, pv=6.0) for h in hrs]
    same, r, kept = cap_export(sunny, {}, p.capacity_kwh, run)
    assert kept and exported_kwh(r.hours) <= 72 + 0.02 * p.capacity_kwh


def test_sell_within_pv_counts_each_month_apart():
    """A horizon over the month's end: the new month starts with nothing but its own PV."""
    from dataclasses import replace

    from core.optimizer import cap_export, exported_kwh
    p = replace(LIVE_1110, reserve_price_margin=0.3)
    start = datetime(2026, 11, 30, 21)
    hrs = [replace(h, start=start + timedelta(hours=i)) for i, h in
           enumerate(day(BUY_1110, SELL_1110, load=LOAD_1110))]

    def run(hs):
        return optimize(hs, 90, p, Strategy.MAX_GRID_TRADING, arbitrage=True, grid_energy=True)

    assert exported_kwh(run(hrs).hours, (2026, 12)) > 1
    _, r, kept = cap_export(hrs, {(2026, 11): 500.0}, p.capacity_kwh, run)
    assert kept and exported_kwh(r.hours, (2026, 12)) <= 0.02 * p.capacity_kwh
    assert exported_kwh(r.hours, (2026, 11)) > 5


def test_running_hour_with_seconds_left_off_grid_soc():
    # replanning at hh:59:58: the running hour has 2 s, so no neighbouring SoC step (5 %) is
    # reachable from an off-grid 57 % - idle must still be possible (was KeyError (57, ...))
    from dataclasses import replace

    hours = day(G13_BUY, FLAT_SELL)
    hours[0] = replace(hours[0], duration_h=2 / 3600, load=0.0005)
    r = optimize(hours, 57, P, Strategy.SELF_CONSUMPTION)
    assert len(r.hours) == 24
    assert r.hours[0].soc_start == 57 and r.hours[0].soc_end == 57
