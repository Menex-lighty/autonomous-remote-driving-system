import math

import pytest

from web.safety import sanitize_controls, SafetyMonitor

LIMITS = {"steering_limits": [-35, 35], "watchdog_timeout_ms": 500,
          "failsafe_brake": 100}


# -- sanitize_controls -----------------------------------------------------
def test_sanitize_clamps_and_types():
    clean, rejected = sanitize_controls(
        {"steering": 999, "brake": -5, "accelerator": 150}, LIMITS)
    assert clean["steering"] == 35
    assert clean["brake"] == 0.0
    assert clean["accelerator"] == 100.0
    assert rejected == []


def test_sanitize_rejects_non_numeric_and_nan():
    clean, rejected = sanitize_controls(
        {"steering": "abc", "brake": float("nan"), "accelerator": float("inf")},
        LIMITS)
    assert clean == {}
    assert set(rejected) == {"steering", "brake", "accelerator"}


def test_sanitize_bool_and_mode_and_unknown_keys():
    clean, rejected = sanitize_controls(
        {"speed_cap": True, "control_mode": "AUTONOMOUS", "junk": 1,
         "steering": 1}, LIMITS)
    assert clean["speed_cap"] is True
    assert clean["control_mode"] == "AUTONOMOUS"
    assert clean["steering"] == 1
    assert "junk" not in clean
    # a non-bool speed_cap is rejected (1 is not True)
    clean2, rejected2 = sanitize_controls({"speed_cap": 1}, LIMITS)
    assert "speed_cap" in rejected2
    # a bad mode is rejected
    _, rejected3 = sanitize_controls({"control_mode": "NOPE"}, LIMITS)
    assert "control_mode" in rejected3


# -- SafetyMonitor watchdog ------------------------------------------------
class _State:
    def __init__(self):
        self.last_command_monotonic = 0.0
        self._driver = True
        self._estop = False

    def has_driver(self):
        return self._driver

    def is_estopped(self):
        return self._estop

    def set_estop(self, v):
        self._estop = v


class _Sock:
    def __init__(self):
        self.events = []

    def emit(self, name, *a, **k):
        self.events.append(name)


def _monitor():
    t = [100.0]
    st = _State()
    sk = _Sock()
    fired = []

    def failsafe():
        fired.append(1)
        return {"steering": 0, "brake": 100, "accelerator": 0}

    mon = SafetyMonitor(st, sk, apply_failsafe=failsafe, cfg=LIMITS,
                        clock=lambda: t[0])
    return mon, st, sk, fired, t


def test_watchdog_no_trip_within_timeout():
    mon, st, sk, fired, t = _monitor()
    mon.feed()
    t[0] = 100.4
    mon.check()
    assert not fired


def test_watchdog_trips_after_timeout_once():
    mon, st, sk, fired, t = _monitor()
    mon.feed()
    t[0] = 100.6
    mon.check()
    assert fired == [1]
    assert "watchdog_triggered" in sk.events
    mon.check()  # no double-trip
    assert fired == [1]


def test_watchdog_fresh_feed_clears_trip():
    mon, st, sk, fired, t = _monitor()
    mon.feed()
    t[0] = 100.6
    mon.check()
    mon.feed()          # driver recovered
    t[0] = 100.7
    mon.check()
    assert fired == [1]  # still only the first trip


def test_watchdog_disarmed_without_driver():
    mon, st, sk, fired, t = _monitor()
    st._driver = False
    mon.feed()
    t[0] = 200.0
    mon.check()
    assert not fired


def test_estop_latches_and_resets():
    mon, st, sk, fired, t = _monitor()
    mon.engage_estop("test")
    assert st.is_estopped() is True
    assert "estop_status" in sk.events
    mon.reset_estop()
    assert st.is_estopped() is False
