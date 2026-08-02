"""Mock :class:`~web.interfaces.ControlBackend`.

Logs accepted control updates (throttled, since they arrive at heartbeat rate)
instead of actuating anything. Useful as a stand-in for a real control
arbitrator during UI development and tests.
"""
from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)


class LoggingControlBackend:
    def __init__(self, config: dict | None = None):
        self.mode = "MANUAL"
        self._last_log = 0.0
        self._log_period = 1.0  # seconds between control logs
        logger.info("LoggingControlBackend initialised")

    def initialize_controllers(self) -> None:
        logger.info("LoggingControlBackend: controllers initialised")

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        logger.info("LoggingControlBackend: mode -> %s", mode)

    def send_controls(self, controls: dict) -> None:
        now = time.monotonic()
        if now - self._last_log >= self._log_period:
            self._last_log = now
            logger.info("LoggingControlBackend controls: %s", controls)
