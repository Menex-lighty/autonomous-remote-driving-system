"""Mock :class:`~web.interfaces.SimulatorInterface`.

Generates an animated synthetic camera frame (moving band + live timestamp) and
a couple of drifting radar objects, so the whole UI -- camera feed, radar
overlay, vehicle-state panel -- visibly works with no real simulator attached.
"""
from __future__ import annotations

import logging
import math
import time

import cv2
import numpy as np

logger = logging.getLogger(__name__)


class MockSimulator:
    """Synthetic simulator for demos, tests, and clone-and-run."""

    def __init__(self, config: dict | None = None):
        config = config or {}
        self.ip = config.get("ip", "127.0.0.1")
        self.port = config.get("port", 2210)
        self._connected = False
        self._running = False
        self._frame_idx = 0
        self._last_controls = (0.0, 0.0, 0.0)
        self._width = 640
        self._height = 480
        logger.info("MockSimulator initialised (%s:%s)", self.ip, self.port)

    # -- lifecycle ---------------------------------------------------------
    def connect(self) -> bool:
        self._connected = True
        logger.info("MockSimulator connected")
        return True

    def disconnect(self) -> None:
        self._connected = False
        self._running = False
        logger.info("MockSimulator disconnected")

    def is_connected(self) -> bool:
        return self._connected

    def is_simulation_running(self) -> bool:
        return self._running

    def start_simulation(self, testrun=None) -> bool:
        self._running = True
        logger.info("MockSimulator running testrun: %s", testrun)
        return True

    def stop_simulation(self) -> bool:
        self._running = False
        return True

    def get_available_testruns(self) -> list:
        return ["Mock_Straight", "Mock_Curve", "Mock_City"]

    # -- data --------------------------------------------------------------
    def get_camera_frame(self):
        """Return an animated 640x480 BGR test frame."""
        self._frame_idx += 1
        h, w = self._height, self._width
        frame = np.zeros((h, w, 3), dtype=np.uint8)

        # Gradient background so compression has something to chew on.
        grad = np.linspace(20, 90, w, dtype=np.uint8)
        frame[:, :, 0] = grad[np.newaxis, :]
        frame[:, :, 1] = 40

        # A vertical band that sweeps left-to-right for visible motion.
        band_x = int((self._frame_idx * 6) % w)
        cv2.rectangle(frame, (band_x, 0), (band_x + 40, h), (0, 180, 255), -1)

        # Fake horizon + lane hint so lane/obj toggles have context.
        cv2.line(frame, (0, int(h * 0.55)), (w, int(h * 0.55)), (120, 120, 120), 1)
        cv2.line(frame, (int(w * 0.35), h), (int(w * 0.5), int(h * 0.55)),
                 (200, 200, 200), 2)
        cv2.line(frame, (int(w * 0.65), h), (int(w * 0.5), int(h * 0.55)),
                 (200, 200, 200), 2)

        cv2.putText(frame, "MOCK SIMULATOR", (10, 60),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
        cv2.putText(frame, time.strftime("%H:%M:%S"), (10, h - 20),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
        cv2.putText(frame, f"frame {self._frame_idx}", (w - 170, h - 20),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
        return frame

    def get_radar_data(self):
        """Return a few synthetic radar objects with drifting geometry."""
        t = self._frame_idx * 0.05
        return [
            {
                "id": 1,
                "distance": 30 + 10 * math.sin(t),
                "angle": 0.2 * math.sin(t * 0.7),
                "relative_speed": -2.0 * math.cos(t),
            },
            {
                "id": 2,
                "distance": 55 + 5 * math.cos(t * 0.5),
                "angle": -0.3,
                "relative_speed": 1.0,
            },
        ]

    def get_vehicle_state(self) -> dict:
        steering, throttle, brake = self._last_controls
        speed = max(0.0, throttle * 40.0 - brake * 30.0)
        return {
            "speed": round(speed, 1),
            "rpm": int(speed * 80),
            "steering": steering,
            "throttle": throttle,
            "brake": brake,
        }

    def set_control_commands(self, steering, throttle, brake) -> None:
        self._last_controls = (steering, throttle, brake)
        logger.debug(
            "MockSimulator controls: steer=%.2f throttle=%.2f brake=%.2f",
            steering, throttle, brake,
        )
