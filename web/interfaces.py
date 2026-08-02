"""Extension-point contracts for the remote-driving top layer.

These are ``typing.Protocol`` definitions (structural typing), so a user's own
control stack / simulator / CV model conforms simply by having the right
methods -- it never needs to import from this repo or inherit a base class.

The plugin loader (:mod:`web.plugins`) checks implementations against these
protocols at startup and logs a warning on mismatch, but never hard-fails on
it: a duck-typed object that is "close enough" still runs.

Concrete implementations live behind config keys and are instantiated by the
loader, which passes the plugin's config section as ``config=<section>`` (with
a ``**section`` fallback). Constructors are therefore intentionally *not* part
of any protocol below.
"""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable

import numpy as np


@runtime_checkable
class SimulatorInterface(Protocol):
    """A driving simulator / vehicle telemetry source (e.g. IPG CarMaker).

    Mirrors exactly the surface the web layer calls. ``get_camera_frame``
    returns a BGR ``HxWx3`` uint8 array or ``None`` when no frame is available.
    ``get_radar_data`` returns a list of dicts with at least the keys
    ``distance`` (m), ``angle`` (rad) and ``relative_speed`` (m/s).
    """

    ip: str
    port: int

    def connect(self) -> bool: ...

    def disconnect(self) -> None: ...

    def is_connected(self) -> bool: ...

    def is_simulation_running(self) -> bool: ...

    def start_simulation(self, testrun: Optional[str]) -> bool: ...

    def stop_simulation(self) -> bool: ...

    def get_available_testruns(self) -> list: ...

    def get_camera_frame(self) -> Optional[np.ndarray]: ...

    def get_radar_data(self) -> Optional[list]: ...

    def get_vehicle_state(self) -> dict: ...

    def set_control_commands(
        self, steering: float, throttle: float, brake: float
    ) -> None: ...


@runtime_checkable
class ControlBackend(Protocol):
    """A control-arbitration / actuation backend (e.g. manual/autonomous mux).

    ``send_controls`` is invoked once per *accepted* (validated, in-authority)
    control update with the sanitized control dict
    ``{'steering', 'brake', 'accelerator', 'speed_cap'}``.
    """

    def initialize_controllers(self) -> None: ...

    def set_mode(self, mode: str) -> None: ...

    def send_controls(self, controls: dict) -> None: ...


@runtime_checkable
class CVPipeline(Protocol):
    """A computer-vision overlay pipeline.

    ``process_frame`` takes a BGR frame and returns a BGR frame (optionally
    annotated). The two boolean flags reflect current toggle state and are read
    by the web layer to report status back to clients.
    """

    object_detection_enabled: bool
    lane_detection_enabled: bool

    def process_frame(self, frame: np.ndarray) -> np.ndarray: ...

    def set_object_detection(self, enabled: bool) -> bool: ...

    def set_lane_detection(self, enabled: bool) -> bool: ...

    def get_status(self) -> dict: ...
