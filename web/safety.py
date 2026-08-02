"""Server-side safety layer: input sanitisation, watchdog, latched e-stop.

Nothing here trusts the client. Every control value is clamped/validated on the
server; a command watchdog forces a fail-safe if the driver's heartbeat stops;
and a latched emergency stop overrides everything until an explicit reset.

The watchdog runs as a ``socketio.start_background_task`` — under the required
``async_mode='threading'`` that is a real daemon thread using
``time.monotonic()``.
"""
from __future__ import annotations

import logging
import math
import time
from typing import Callable

logger = logging.getLogger(__name__)

VALID_MODES = {"MANUAL", "AUTONOMOUS"}


def sanitize_controls(data: dict, limits: dict) -> tuple[dict, list[str]]:
    """Validate/clamp a raw control payload.

    Returns ``(clean, rejected)`` where ``clean`` contains only well-formed,
    clamped values and ``rejected`` names the fields that were dropped.

    * ``steering`` -> float, clamped to ``limits['steering_limits']``
    * ``brake`` / ``accelerator`` -> float, clamped to ``[0, 100]``
    * ``speed_cap`` -> only accepted if a real bool
    * ``control_mode`` -> only accepted if in :data:`VALID_MODES`
    * unknown keys dropped
    """
    clean: dict = {}
    rejected: list[str] = []
    smin, smax = limits.get("steering_limits", [-35, 35])

    def as_number(value):
        if isinstance(value, bool):  # bool is a subclass of int; reject it here
            raise ValueError("bool is not a number")
        num = float(value)
        if math.isnan(num) or math.isinf(num):
            raise ValueError("nan/inf")
        return num

    if "steering" in data:
        try:
            clean["steering"] = max(smin, min(smax, as_number(data["steering"])))
        except (TypeError, ValueError):
            rejected.append("steering")

    for key in ("brake", "accelerator"):
        if key in data:
            try:
                clean[key] = max(0.0, min(100.0, as_number(data[key])))
            except (TypeError, ValueError):
                rejected.append(key)

    if "speed_cap" in data:
        if isinstance(data["speed_cap"], bool):
            clean["speed_cap"] = data["speed_cap"]
        else:
            rejected.append("speed_cap")

    if "control_mode" in data:
        if data["control_mode"] in VALID_MODES:
            clean["control_mode"] = data["control_mode"]
        else:
            rejected.append("control_mode")

    return clean, rejected


class SafetyMonitor:
    """Command watchdog + latched emergency stop.

    Parameters
    ----------
    state : web.state.AppState
    socketio : the SocketIO server (for broadcasting safety events)
    apply_failsafe : callable that pushes fail-safe controls through the normal
        fan-out (arduino/simulator/control backend) and broadcasts them.
    cfg : the ``safety`` config section.
    clock : injectable monotonic clock (for tests); defaults to time.monotonic.
    """

    def __init__(self, state, socketio, apply_failsafe: Callable, cfg: dict,
                 clock: Callable[[], float] = time.monotonic):
        self.state = state
        self.socketio = socketio
        self.apply_failsafe = apply_failsafe
        self.timeout = cfg.get("watchdog_timeout_ms", 500) / 1000.0
        self.failsafe_brake = cfg.get("failsafe_brake", 100)
        # Free an idle driver's slot after this long (0 disables). Much longer
        # than the fail-safe watchdog — it's about not locking others out, not
        # about stopping the vehicle (the watchdog already did that at `timeout`).
        self.idle_release = cfg.get("driver_idle_release_ms", 15000) / 1000.0
        self.clock = clock
        self._running = False
        self._tripped = False  # de-dupe: only fire once per stall

    # -- feed --------------------------------------------------------------
    def feed(self) -> None:
        """Register a fresh valid command / heartbeat from the driver."""
        self.state.last_command_monotonic = self.clock()
        self._tripped = False

    # -- watchdog loop -----------------------------------------------------
    def start(self) -> None:
        self._running = True
        self.socketio.start_background_task(self._loop)
        logger.info("SafetyMonitor watchdog started (timeout=%.0fms)",
                    self.timeout * 1000)

    def stop(self) -> None:
        self._running = False

    def _loop(self) -> None:
        period = max(0.02, self.timeout / 4.0)
        while self._running:
            self.socketio.sleep(period)
            self.check()

    def check(self) -> None:
        """One watchdog evaluation (separated out for testing)."""
        if not self.state.has_driver():
            return
        idle = self.clock() - self.state.last_command_monotonic
        # Idle-driver auto-release: free the slot (independent of trip/e-stop
        # state) so a left/AFK driver can't hold it forever.
        if self.idle_release > 0 and idle > self.idle_release:
            self._release_idle_driver()
            return
        # Fail-safe watchdog: armed only while not already tripped and not
        # e-stopped (e-stop already applied fail-safe).
        if self._tripped or self.state.is_estopped():
            return
        if idle > self.timeout:
            self.trip("heartbeat_timeout")

    def _release_idle_driver(self) -> None:
        """Vacate the driver slot after a long idle so others can take control."""
        sid = self.state.current_driver()
        if sid is None or not self.state.release_control(sid):
            return
        logger.info("Driver %s auto-released after %.0fs idle", sid, self.idle_release)
        self.socketio.emit("driver_status", {"driver_present": False})
        self.socketio.emit("driver_status_self", {"you_are_driver": False}, to=sid)
        self.socketio.emit("log_message",
                           {"message": "Driver auto-released (idle timeout)"})

    def trip(self, reason: str) -> None:
        """Fail-safe due to lost heartbeat / driver disconnect (NOT latched).

        A subsequent valid command clears it (deadman semantics).
        """
        self._tripped = True
        logger.warning("Watchdog tripped: %s -> fail-safe", reason)
        controls = self.apply_failsafe()
        self.socketio.emit("watchdog_triggered", {"reason": reason})
        self.socketio.emit("control_update", controls)

    # -- emergency stop (latched) -----------------------------------------
    def engage_estop(self, source: str) -> None:
        self.state.set_estop(True)
        logger.warning("EMERGENCY STOP engaged (%s)", source)
        controls = self.apply_failsafe()
        self.socketio.emit("estop_status", {"latched": True, "source": source})
        self.socketio.emit("control_update", controls)

    def reset_estop(self) -> None:
        self.state.set_estop(False)
        self._tripped = False
        logger.info("Emergency stop reset")
        self.socketio.emit("estop_status", {"latched": False})
