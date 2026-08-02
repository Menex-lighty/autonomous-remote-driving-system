import logging
import os

import cv2
import numpy as np
import torch

from .ego_lanes import extract_ego_lanes

# Set up logger
logger = logging.getLogger(__name__)

# Object detection can use Ultralytics if it's installed; otherwise the
# pipeline falls back to raw torch loading. We never auto-install here -- a
# missing optional dependency must not have side effects at import time.
try:
    from ultralytics import YOLO

    ULTRALYTICS_AVAILABLE = True
    logger.info("Ultralytics package is available")
except ImportError:
    ULTRALYTICS_AVAILABLE = False
    logger.warning(
        "Ultralytics not installed; object detection will use torch fallback "
        "loaders. Install the CV extras (requirements-cv.txt) to enable it."
    )


class ModelPipeline:
    """Combined pipeline for object detection and lane detection"""

    def __init__(self, device="0", config=None):
        config = config or {}
        device = config.get("device", device)
        self.device = self._select_device(device)
        self.object_model = None
        self.lane_model = None

        # Weight paths come from config (already resolved to absolute paths by
        # web.config against the repo root), with the legacy locations as
        # defaults so the class still works if constructed directly.
        self.object_model_path = config.get("object_weights", "web/models/yolov5s.pt")
        self.lane_model_path = config.get("lane_weights", "web/models/yolopv2.pt")

        # Verify model files exist
        if not os.path.exists(self.object_model_path):
            logger.error(f"Object model file not found: {self.object_model_path}")
        else:
            logger.info(f"Object model file exists: {self.object_model_path}")

        if not os.path.exists(self.lane_model_path):
            logger.error(f"Lane model file not found: {self.lane_model_path}")
        else:
            logger.info(f"Lane model file exists: {self.lane_model_path}")

        # Configuration
        self.img_size = 640
        self.conf_thres = 0.3
        self.iou_thres = 0.45
        self.line_thickness = 3

        # Lane detection parameters
        self.height_limit = 0.7
        self.center_offset = 0.1
        self.center_line_position = 0.8
        self.center_line_length = 0.005
        self.show_markers = True
        self.center_line_position = 0.7  # 70% from top
        self.center_line_length = 0.01  # 1% of image height
        self.center_offset = 0.0
        self.show_driving_area = True
        self.show_yolopv2_detection = True

        # State flags
        self.object_detection_enabled = False
        self.lane_detection_enabled = False

    def _select_device(self, device):
        """Select device (CPU or GPU)"""
        if device.lower() == "cpu":
            return torch.device("cpu")
        else:
            return torch.device("cuda:0" if torch.cuda.is_available() else "cpu")

    def visualize_drivable_area(self, frame, drivable_mask):
        """Visualize drivable area segmentation mask on the original frame"""
        try:
            # Debug info
            logger.info(
                f"Drivable mask shape: {drivable_mask.shape}, Frame shape: {frame.shape[:2]}"
            )

            # Check if mask is valid
            if drivable_mask is None or drivable_mask.size == 0:
                logger.error("Drivable mask is None or empty")
                return frame

            # Handle multi-channel mask - extract the first channel if needed
            if len(drivable_mask.shape) > 2:
                logger.info("Converting multi-channel mask to single channel")
                drivable_mask = (
                    drivable_mask[0] if drivable_mask.shape[0] <= 3 else drivable_mask
                )

            # Resize mask to match frame size if needed
            if drivable_mask.shape[:2] != frame.shape[:2]:
                try:
                    drivable_mask = cv2.resize(
                        drivable_mask, (frame.shape[1], frame.shape[0])
                    )
                except Exception as e:
                    logger.error(f"Error resizing drivable mask: {e}")
                    return frame

            # Threshold to create binary mask
            if drivable_mask.dtype != np.uint8:
                drivable_mask = (drivable_mask < 0.3).astype(np.uint8) * 255

            # Create colored visualization mask (green for drivable area)
            vis_mask = np.zeros_like(frame)
            vis_mask[drivable_mask > 127] = [0, 128, 0]

            # Blend with original frame
            alpha = 0.3
            return cv2.addWeighted(frame, 1, vis_mask, alpha, 0)
        except Exception as e:
            logger.error(f"Exception in visualize_drivable_area: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return frame

    def configure_for_ipg(self, camera_fov=60.0, camera_position="front"):  # noqa: C901
        """Configure pipeline for IPG CarMaker camera"""
        self.camera_fov = camera_fov
        self.camera_position = camera_position

        if camera_position == "front":
            self.height_limit = 0.6
            self.center_offset = 0.0
            self.center_line_position = 0.8
            self.center_line_length = 0.005
            self.show_markers = True
        elif camera_position == "dashboard":
            self.height_limit = 0.7
            self.center_offset = 0.05
            self.center_line_position = 0.85
            self.center_line_length = 0.008
            self.show_markers = True
        elif camera_position == "rear":
            self.height_limit = 0.6
            self.center_offset = 0.0
            self.center_line_position = 0.7
            self.center_line_length = 0.005
            self.show_markers = True

        self.conf_thres = 0.3
        self.iou_thres = 0.45
        self.line_thickness = 3

        logger.info(
            f"Model pipeline configured for IPG camera: {camera_position}, FOV: {camera_fov}"
        )
        return True

    def load_object_model(self):  # noqa: C901
        """Load the object detection model with multiple fallback options"""
        if self.object_model is not None:
            return True

        try:
            logger.info(f"Loading object detection model from {self.object_model_path}")

            if ULTRALYTICS_AVAILABLE:
                try:
                    self.object_model = YOLO(self.object_model_path)
                    logger.info(
                        "Object detection model loaded successfully using Ultralytics"
                    )
                    return True
                except Exception as e:
                    logger.error(f"Failed to load with Ultralytics: {e}")

            try:
                self.object_model = torch.load(
                    self.object_model_path, map_location=self.device
                )
                logger.info(
                    "Object detection model loaded successfully using torch.load"
                )
                return True
            except Exception as e:
                logger.error(f"Failed to load with torch.load: {e}")

            try:
                self.object_model = torch.jit.load(
                    self.object_model_path, map_location=self.device
                )
                logger.info(
                    "Object detection model loaded successfully using torch.jit.load"
                )
                return True
            except Exception as e:
                logger.error(f"Failed to load with torch.jit.load: {e}")

            logger.error("All model loading approaches failed")
            return False

        except Exception as e:
            logger.error(f"Failed to load object detection model: {e}")
            return False

    def load_lane_model(self):
        """Load the lane detection model with JIT-specific handling"""
        if self.lane_model is not None:
            return True

        try:
            logger.info(f"Loading lane detection model from {self.lane_model_path}")

            try:
                self.lane_model = torch.jit.load(
                    self.lane_model_path, map_location=self.device
                )
                logger.info(
                    "Lane detection model loaded successfully using torch.jit.load"
                )
                return True
            except Exception as e:
                logger.error(f"Failed to load with torch.jit.load: {e}")

            try:
                self.lane_model = torch.load(
                    self.lane_model_path, map_location=self.device
                )
                logger.info("Lane detection model loaded successfully using torch.load")
                return True
            except Exception as e:
                logger.error(f"Failed to load with torch.load: {e}")

            if ULTRALYTICS_AVAILABLE:
                try:
                    self.lane_model = YOLO(self.lane_model_path)
                    logger.info(
                        "Lane detection model loaded successfully using Ultralytics"
                    )
                    return True
                except Exception as e:
                    logger.error(f"Failed to load with Ultralytics: {e}")

            logger.error("All lane model loading approaches failed")
            return False

        except Exception as e:
            logger.error(f"Failed to load lane detection model: {e}")
            return False

    def process_frame(self, frame):  # noqa: C901
        """Process a frame with enabled models"""
        if not self.object_detection_enabled and not self.lane_detection_enabled:
            return frame

        processed_frame = frame.copy()

        if self.object_detection_enabled:
            if self.load_object_model():
                try:
                    if ULTRALYTICS_AVAILABLE and isinstance(self.object_model, YOLO):
                        results = self.object_model(
                            processed_frame, conf=self.conf_thres, iou=self.iou_thres
                        )
                        processed_frame = results[0].plot(
                            line_width=self.line_thickness
                        )
                    else:
                        img = self.preprocess_frame(frame)
                        with torch.no_grad():
                            outputs = self.object_model(img)
                            processed_frame = self.visualize_object_detection(
                                processed_frame, outputs
                            )
                except Exception as e:
                    logger.error(f"Error processing object detection: {e}")

        if self.lane_detection_enabled:
            if self.load_lane_model():
                try:
                    img = self.preprocess_frame(frame)
                    with torch.no_grad():
                        outputs = self.lane_model(img)

                        if isinstance(outputs, (list, tuple)):
                            if (
                                self.show_driving_area
                                and len(outputs) > 1
                                and outputs[1] is not None
                            ):
                                da_mask = self.tensor_to_numpy(outputs[1])
                                processed_frame = self.visualize_drivable_area(
                                    processed_frame, da_mask
                                )

                            if len(outputs) >= 3:
                                lane_mask = self.tensor_to_numpy(outputs[2])
                                processed_frame = self.visualize_lane_mask(
                                    processed_frame, lane_mask
                                )
                            else:
                                logger.warning(
                                    f"Unexpected number of outputs: {len(outputs)}"
                                )
                        else:
                            logger.warning(f"Unexpected output type: {type(outputs)}")

                except Exception as e:
                    logger.error(f"Error processing lane detection: {e}")
                    import traceback
                    logger.error(traceback.format_exc())

        return processed_frame

    def preprocess_frame(self, frame):
        """Preprocess a frame for neural network input"""
        img = cv2.resize(frame, (self.img_size, self.img_size))
        img = img[:, :, ::-1].copy()
        img = img.transpose(2, 0, 1)
        img = np.ascontiguousarray(img)
        img = torch.from_numpy(img).to(self.device).float()
        img /= 255.0
        if img.ndimension() == 3:
            img = img.unsqueeze(0)
        return img

    def tensor_to_numpy(self, tensor):
        """Convert a PyTorch tensor to NumPy array for visualization"""
        if tensor.ndimension() == 4:
            tensor = tensor[0]
        if tensor.ndimension() == 3 and tensor.size(0) == 1:
            tensor = tensor[0]
        array = tensor.cpu().numpy()
        if array.max() <= 1.0 and array.max() > 0:
            array = (array * 255).astype(np.uint8)
        return array

    def visualize_lane_mask(self, frame, lane_mask):
        """Visualize lane segmentation mask with ego lanes extraction on the original frame"""
        if lane_mask.shape[:2] != frame.shape[:2]:
            lane_mask = cv2.resize(lane_mask, (frame.shape[1], frame.shape[0]))
        if lane_mask.dtype != np.uint8:
            lane_mask = (lane_mask > 0.5).astype(np.uint8) * 255
        ego_lanes_mask = extract_ego_lanes(
            lane_mask,
            height_limit=self.height_limit,
            line_thickness=self.line_thickness,
            center_offset=self.center_offset,
        )
        vis_mask = np.zeros_like(frame)
        vis_mask[ego_lanes_mask > 0] = [0, 255, 255]
        if self.show_markers:
            h, w = frame.shape[:2]
            center_y = int(h * self.center_line_position)
            center_x = int(w * 0.5 + w * self.center_offset)
            line_length = int(h * self.center_line_length)
            cv2.line(
                frame,
                (center_x, center_y - line_length),
                (center_x, center_y + line_length),
                (0, 0, 255),
                2,
            )
        alpha = 0.5
        return cv2.addWeighted(frame, 1, vis_mask, alpha, 0)

    def visualize_object_detection(self, frame, outputs):
        """Visualize object detection results on the original frame"""
        try:
            detections = outputs.detach().cpu().numpy()
            if len(detections.shape) >= 2 and detections.shape[1] >= 6:
                for det in detections:
                    x1, y1, x2, y2, conf, cls = det[:6]
                    if conf < self.conf_thres:
                        continue
                    h, w = frame.shape[:2]
                    x1, x2 = int(x1 * w), int(x2 * w)
                    y1, y2 = int(y1 * h), int(y2 * h)
                    cv2.rectangle(
                        frame,
                        (x1, y1),
                        (x2, y2),
                        (0, 255, 0),
                        self.line_thickness,
                    )
                    label = f"Class {int(cls)}: {conf:.2f}"
                    cv2.putText(
                        frame,
                        label,
                        (x1, y1 - 10),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.5,
                        (0, 255, 0),
                        2,
                    )
        except Exception as e:
            logger.error(f"Error visualizing object detection: {e}")
        return frame

    def set_object_detection(self, enabled):
        """Enable or disable object detection"""
        self.object_detection_enabled = enabled
        return self.object_detection_enabled

    def set_lane_detection(self, enabled):
        """Enable or disable lane detection"""
        self.lane_detection_enabled = enabled
        return self.lane_detection_enabled

    def get_status(self):
        """Get the current status of the pipeline"""
        return {
            "object_detection_enabled": self.object_detection_enabled,
            "lane_detection_enabled": self.lane_detection_enabled,
            "object_model_loaded": self.object_model is not None,
            "lane_model_loaded": self.lane_model is not None,
            "device": str(self.device),
            "lane_params": {
                "height_limit": self.height_limit,
                "center_offset": self.center_offset,
                "center_line_position": self.center_line_position,
                "center_line_length": self.center_line_length,
                "show_markers": self.show_markers,
            },
        }
