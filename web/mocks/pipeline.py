"""Mock :class:`~web.interfaces.CVPipeline`.

Pass-through: returns frames unchanged. When a toggle is on it stamps a small
label so the UI toggles have a visible effect without any real model / weights.
"""
from __future__ import annotations

import logging

import cv2

logger = logging.getLogger(__name__)


class PassthroughPipeline:
    def __init__(self, config: dict | None = None):
        self.object_detection_enabled = False
        self.lane_detection_enabled = False
        logger.info("PassthroughPipeline initialised (no CV models)")

    def process_frame(self, frame):
        if not self.object_detection_enabled and not self.lane_detection_enabled:
            return frame
        out = frame.copy()
        labels = []
        if self.object_detection_enabled:
            labels.append("obj")
        if self.lane_detection_enabled:
            labels.append("lane")
        cv2.putText(
            out, "CV passthrough: " + "+".join(labels),
            (10, out.shape[0] - 45),
            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2,
        )
        return out

    def set_object_detection(self, enabled: bool) -> bool:
        self.object_detection_enabled = bool(enabled)
        return self.object_detection_enabled

    def set_lane_detection(self, enabled: bool) -> bool:
        self.lane_detection_enabled = bool(enabled)
        return self.lane_detection_enabled

    def get_status(self) -> dict:
        return {
            "object_detection_enabled": self.object_detection_enabled,
            "lane_detection_enabled": self.lane_detection_enabled,
            "object_model_loaded": False,
            "lane_model_loaded": False,
            "device": "none (mock)",
        }
