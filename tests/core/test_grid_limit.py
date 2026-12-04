from datetime import datetime, timedelta

from core.grid_limit import Action, LimitConfig, LimiterState, Reading, step

T0 = datetime(2026, 12, 4, 14, 0)
CFG = LimitConfig(limit_kw=15.0, tesla_minutes=10, battery_minutes=5)


def rd(total, phases=None, amps=16.0, tesla_kw=11.0, on=True, plugged=True, bat_a=180.0, bat_kw=0.0):
    return Reading(total, tuple(phases or [total / 3] * 3), amps, tesla_kw, on, plugged, bat_a, bat_kw, 52.0)


def kinds(acts: list[Action]):
    return [(a.device, a.kind, a.value) for a in acts]


def test_off_or_below_the_threshold_does_nothing():
    st = LimiterState()
    assert step(LimitConfig(limit_kw=0), st, rd(20), T0) == []
    assert step(CFG, st, rd(12), T0) == [] and not st.limiting


def test_car_current_goes_down_by_what_the_excess_needs():
    st = LimiterState()
    # 17 kW over 15 kW: 2 kW / (11 kW / 16 A = 0.6875 kW/A) -> 3 A
    acts = step(CFG, st, rd(17), T0)
    assert kinds(acts) == [("tesla", "amps", 13.0)]
    assert st.tesla.original == 16 and st.tesla.value == 13


def test_one_phase_over_its_third_cuts_even_with_the_total_below():
    st = LimiterState()
    acts = step(CFG, st, rd(14, phases=[6.0, 4.0, 4.0]), T0)  # L1 1 kW over 5 kW -> 1 / 0.23 = 5 A
    assert kinds(acts) == [("tesla", "amps", 11.0)]


def test_below_5_amps_the_car_stops_and_the_battery_takes_the_rest():
    st = LimiterState()
    acts = step(CFG, st, rd(30, bat_kw=6.0), T0)  # 15 kW over: car 11 kW stops, battery 4 kW
    assert acts[0] == Action("tesla", "switch", False, acts[0].reason)
    assert acts[1].device == "battery" and acts[1].value < 115 - 70  # ~77 A off from 115 A taken
    assert st.tesla.paused and st.battery.original == 180


def test_pause_mode_stops_at_once_and_waits_for_room_and_the_minimum_time():
    cfg = LimitConfig(limit_kw=15.0, tesla_mode="pause", tesla_minutes=10)
    st = LimiterState()
    assert kinds(step(cfg, st, rd(16), T0)) == [("tesla", "switch", False)]
    car_off = dict(tesla_kw=0.0, on=False)
    # room, but the minimum time is not over
    assert step(cfg, st, rd(4, **car_off), T0 + timedelta(minutes=5)) == []
    # time over, but the full 16 A (11 kW) would not fit: back at what fits, then up in steps
    acts = step(cfg, st, rd(8, **car_off), T0 + timedelta(minutes=11))
    assert kinds(acts) == [("tesla", "amps", 9.0), ("tesla", "switch", True)]


def test_pause_fixed_resumes_after_the_minutes_whatever_the_load():
    cfg = LimitConfig(limit_kw=15.0, tesla_mode="pause_fixed", tesla_minutes=10)
    st = LimiterState()
    step(cfg, st, rd(16), T0)
    acts = step(cfg, st, rd(14.5, tesla_kw=0.0, on=False), T0 + timedelta(minutes=10))
    assert kinds(acts) == [("tesla", "switch", True)] and st.tesla is None


def test_a_cut_still_settling_is_not_cut_again():
    st = LimiterState()
    step(CFG, st, rd(17), T0)
    # 30 s later the car still draws 11 kW (setting 13 A): the expected drop counts as done
    assert step(CFG, st, rd(17, amps=13.0), T0 + timedelta(seconds=30)) == []


def test_restore_goes_up_in_steps_after_the_minimum_time():
    st = LimiterState()
    step(CFG, st, rd(20), T0)  # 5 kW over -> 8 A off
    assert st.tesla.value == 8
    r = rd(8, amps=8.0, tesla_kw=5.5)
    assert step(CFG, st, r, T0 + timedelta(minutes=9)) == []
    assert kinds(step(CFG, st, r, T0 + timedelta(minutes=10))) == [("tesla", "amps", 10.0)]
    assert step(CFG, st, r, T0 + timedelta(minutes=10, seconds=30)) == []  # one step a minute
    r = rd(9, amps=10.0, tesla_kw=6.9)
    assert kinds(step(CFG, st, r, T0 + timedelta(minutes=11))) == [("tesla", "amps", 12.0)]


def test_battery_comes_back_before_the_car():
    st = LimiterState()
    step(CFG, st, rd(30, bat_kw=6.0), T0)
    later = rd(3, amps=16.0, tesla_kw=0.0, on=False, bat_a=st.battery.value, bat_kw=0.5)
    acts = step(CFG, st, later, T0 + timedelta(minutes=6))
    assert [a.device for a in acts] == ["battery"]


def test_hand_change_and_unplugging_release_the_car():
    st = LimiterState()
    step(CFG, st, rd(17), T0)
    step(CFG, st, rd(12, amps=20.0), T0 + timedelta(minutes=4))  # the owner set 20 A
    assert st.tesla is None
    step(CFG, st, rd(17), T0 + timedelta(minutes=5))
    acts = step(CFG, st, rd(5, amps=13.0, tesla_kw=0, on=False, plugged=False), T0 + timedelta(minutes=6))
    assert kinds(acts) == [("tesla", "amps", 16.0)] and st.tesla is None


def test_switching_the_limiter_off_gives_everything_back():
    st = LimiterState()
    step(CFG, st, rd(30, bat_kw=6.0), T0)
    acts = step(LimitConfig(limit_kw=0), st, rd(30, tesla_kw=0, on=False, bat_kw=2.0), T0 + timedelta(minutes=1))
    assert kinds(acts) == [("battery", "amps", 180.0), ("tesla", "switch", True)]
    assert not st.limiting


def test_state_survives_a_restart():
    st = LimiterState()
    step(CFG, st, rd(17), T0)
    back = LimiterState.from_dict(st.to_dict())
    assert back.tesla == st.tesla
