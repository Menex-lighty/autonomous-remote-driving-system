"""Locked shared application state.

All mutable state that used to live in module globals in ``app.py`` (controls,
camera flags, camera-thread lifecycle, driver/e-stop status) lives here behind a
single re-entrant lock. Handlers never touch attributes directly: reads return
copies, writes go through methods, and check-then-act sequences (camera
start/stop, driver take-over) are single locked methods so concurrent SocketIO
handler threads can't race.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional


class AppState:
    def __init__(self):
        self._lock = threading.RLock()

        self.controls = {
            "steering": 0,
            "brake": 0,
            "accelerator": 0,
            "speed_cap": False,
        }

        # Camera / simulator toggles
        self.use_sim_camera = False
        self.use_sim_radar = False
        self.radar_data = None
        self.sim_connected = False

        # Safety / driver
        self.estop_latched = False
        self.driver_sid: Optional[str] = None
        self.last_command_monotonic: float = 0.0

        # Connected clients (spectators + driver) — for the "N watching" readout
        self.client_count = 0

        # Camera thread lifecycle
        self.camera_thread = None
        self.camera_stop = threading.Event()

    # -- controls ----------------------------------------------------------
    def get_controls(self) -> dict:
        with self._lock:
            return dict(self.controls)

    def update_controls(self, patch: dict) -> dict:
        with self._lock:
            self.controls.update(patch)
            return dict(self.controls)

    # -- flags -------------------------------------------------------------
    def snapshot_camera_flags(self) -> tuple[bool, bool]:
        with self._lock:
            return self.use_sim_camera, self.use_sim_radar

    def toggle_flag(self, name: str) -> bool:
        with self._lock:
            cur = bool(getattr(self, name))
            setattr(self, name, not cur)
            return not cur

    def set_flag(self, name: str, value) -> None:
        with self._lock:
            setattr(self, name, value)

    def set_radar(self, objects) -> None:
        with self._lock:
            self.radar_data = objects

    # -- driver arbitration ------------------------------------------------
    def take_control_if_free(self, sid: str) -> bool:
        """Claim the driver slot if empty or already ours."""
        with self._lock:
            if self.driver_sid is None or self.driver_sid == sid:
                self.driver_sid = sid
                return True
            return False

    def release_control(self, sid: str) -> bool:
        """Release the slot if held by ``sid``. Returns True if it was freed."""
        with self._lock:
            if self.driver_sid == sid:
                self.driver_sid = None
                return True
            return False

    def is_driver(self, sid: str) -> bool:
        with self._lock:
            return self.driver_sid == sid

    def has_driver(self) -> bool:
        with self._lock:
            return self.driver_sid is not None

    def current_driver(self) -> Optional[str]:
        """Return the driver's sid (or None) — read under the lock."""
        with self._lock:
            return self.driver_sid

    # -- connected-client census ------------------------------------------
    def add_client(self) -> int:
        with self._lock:
            self.client_count += 1
            return self.client_count

    def remove_client(self) -> int:
        with self._lock:
            self.client_count = max(0, self.client_count - 1)
            return self.client_count

    # -- e-stop ------------------------------------------------------------
    def set_estop(self, latched: bool) -> None:
        with self._lock:
            self.estop_latched = latched

    def is_estopped(self) -> bool:
        with self._lock:
            return self.estop_latched

    # -- watchdog feed -----------------------------------------------------
    def feed(self) -> None:
        with self._lock:
            self.last_command_monotonic = time.monotonic()

    def since_last_command(self) -> float:
        with self._lock:
            return time.monotonic() - self.last_command_monotonic

    # -- camera thread lifecycle ------------------------------------------
    def start_camera(self, target: Callable) -> bool:
        """Start the camera thread iff one isn't already running. Atomic."""
        with self._lock:
            if self.camera_thread is not None and self.camera_thread.is_alive():
                return False
            self.camera_stop.clear()
            self.camera_thread = threading.Thread(target=target, daemon=True)
            self.camera_thread.start()
            return True

    def stop_camera(self) -> bool:
        with self._lock:
            thread = self.camera_thread
            if thread is None or not thread.is_alive():
                self.camera_thread = None
                return False
            self.camera_stop.set()
        # join outside the lock so the thread can finish its current iteration
        thread.join(timeout=1.0)
        with self._lock:
            self.camera_thread = None
        return True

    def camera_active(self) -> bool:
        with self._lock:
            return (
                self.camera_thread is not None
                and self.camera_thread.is_alive()
                and not self.camera_stop.is_set()
            )
