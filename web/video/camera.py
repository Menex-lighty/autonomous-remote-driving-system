"""Camera capture + processing loop and radar overlay.

Extracted from the original ``app.py`` and adapted to:
  * take one locked snapshot of the camera flags per iteration (no shared
    globals),
  * pull frames from the pluggable simulator (``ctx.simulator``) or a local
    webcam,
  * push processed frames to the WebRTC manager when present (Phase 4), and
  * only pay the JPEG+base64 encode cost when a client actually needs the
    fallback transport.
"""
from __future__ import annotations

import base64
import logging
import time

import cv2
import numpy as np

logger = logging.getLogger(__name__)


def visualize_radar_data(frame, radar_objects):
    """Overlay a simple radar plan-view onto the frame."""
    if not radar_objects:
        return frame

    result = frame.copy()
    height, width = result.shape[:2]

    max_range = 100.0  # meters
    center_x = width // 2
    center_y = height - 50
    scale = min(width, height) / (2 * max_range)

    cv2.ellipse(result, (center_x, center_y),
                (int(70 * scale), int(70 * scale)), 0, 180, 360, (0, 255, 255), 1)

    for dist in (20, 40, 60):
        radius = int(dist * scale)
        cv2.circle(result, (center_x, center_y), radius, (0, 255, 255), 1)
        cv2.putText(result, f"{dist}m", (center_x + radius, center_y),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)

    for obj in radar_objects:
        distance = obj.get("distance", 0.0)
        angle = obj.get("angle", 0.0)  # radians
        rel_speed = obj.get("relative_speed", 0.0)

        x = center_x + int(distance * scale * np.sin(angle))
        y = center_y - int(distance * scale * np.cos(angle))

        if rel_speed < -0.5:
            color = (0, 0, 255)      # approaching -> red
        elif rel_speed > 0.5:
            color = (0, 255, 0)      # receding -> green
        else:
            color = (255, 255, 0)    # ~stationary -> yellow

        cv2.circle(result, (x, y), 5, color, -1)
        label = f"{distance:.1f}m, {rel_speed:.1f}m/s"
        cv2.putText(result, label, (x + 10, y),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1)

    return result


def camera_loop(ctx):
    """Continuously capture, process, and publish frames until stopped."""
    logger.info("Camera thread starting")
    state = ctx.state
    cfg = ctx.config
    disable_local = not cfg["camera"].get("enabled", True)
    local_index = cfg["camera"].get("local_index", 0)
    frame_period = 1.0 / max(1, cfg["camera"].get("fps", 20))
    jpeg_quality = int(cfg["video"].get("jpeg_quality", 80))
    base64_enabled = bool(cfg["video"].get("base64_fallback", True))

    local_cap = None
    try:
        if not disable_local:
            local_cap = cv2.VideoCapture(local_index)
            if not local_cap.isOpened():
                logger.warning("Local camera not available")
                local_cap = None
            else:
                logger.info("Local camera opened successfully")

        while not state.camera_stop.is_set():
            use_sim_camera, use_sim_radar = state.snapshot_camera_flags()
            frame = None
            source_text = "No Camera"
            radar_objects = []

            sim = ctx.simulator
            if use_sim_camera and state.sim_connected and sim.is_simulation_running():
                sim_frame = sim.get_camera_frame()
                if sim_frame is not None:
                    frame = sim_frame.copy()
                    source_text = "Sim Camera"
                    if use_sim_radar:
                        radar_objects = sim.get_radar_data() or []
                        state.set_radar(radar_objects)

            if frame is None and local_cap is not None:
                ret, frame = local_cap.read()
                if not ret:
                    logger.warning("Failed to get frame from local camera")
                    time.sleep(0.05)
                    continue
                source_text = "Local Camera"

            if frame is None:
                time.sleep(0.05)
                continue

            processed = ctx.cv_pipeline.process_frame(frame)
            cv2.putText(processed, source_text, (10, 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 0), 2)

            if use_sim_radar and radar_objects:
                processed = visualize_radar_data(processed, radar_objects)

            # Push to WebRTC (cheap pointer swap; encoding happens off-thread).
            if ctx.webrtc is not None:
                ctx.webrtc.push_frame(processed)

            # Only encode base64 when a client needs the fallback transport.
            needs_base64 = base64_enabled and (
                ctx.webrtc is None or ctx.webrtc.fallback_wanted()
            )
            if needs_base64:
                ok, buffer = cv2.imencode(
                    ".jpg", processed,
                    [int(cv2.IMWRITE_JPEG_QUALITY), jpeg_quality],
                )
                if ok:
                    jpg_as_text = base64.b64encode(buffer).decode("utf-8")
                    ctx.socketio.emit("camera_frame", {
                        "image": jpg_as_text,
                        "source": source_text,
                    })

            if use_sim_radar and radar_objects:
                ctx.socketio.emit("radar_data", {"objects": radar_objects})

            time.sleep(frame_period)

        if local_cap is not None:
            local_cap.release()
    except Exception as e:  # noqa: BLE001
        logger.error("Camera thread error: %s", e)
        import traceback
        logger.error(traceback.format_exc())
    logger.info("Camera thread ended")
