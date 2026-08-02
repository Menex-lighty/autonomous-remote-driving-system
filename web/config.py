"""Configuration loading: defaults -> config.yaml -> env -> CLI.

Precedence (lowest to highest): built-in :data:`DEFAULTS`, then an optional
``config.yaml`` (or ``--config PATH``), then environment variables of the form
``RDS_SECTION__KEY`` (double underscore = one level of nesting), then explicit
CLI flags.

All filesystem paths in the config (model weights, IPG project dir) are
resolved relative to the *repo root* -- never the current working directory --
so the app behaves the same no matter where it's launched from.
"""
from __future__ import annotations

import argparse
import copy
import logging
import os
from pathlib import Path
from typing import Optional

import yaml

logger = logging.getLogger(__name__)

# Repo root = parent of the `web/` package directory.
REPO_ROOT = Path(__file__).resolve().parents[1]

ENV_PREFIX = "RDS_"

# Plugin specs pointing at the in-repo mocks -- the defaults, so a fresh clone
# runs with zero external dependencies on the user's control stack.
MOCK_SIMULATOR = "web.mocks.simulator:MockSimulator"
MOCK_CONTROL = "web.mocks.control:LoggingControlBackend"
MOCK_PIPELINE = "web.mocks.pipeline:PassthroughPipeline"

DEFAULTS: dict = {
    "server": {
        "host": "127.0.0.1",          # bind 0.0.0.0 only on a trusted network
        "port": 5000,
        "cors_origins": [],           # [] => same-origin only; list = allow-list
        "debug": False,
        # If set, mutating HTTP routes (/api/estop*, /api/ipg/*, /api/arduino/*)
        # require header `X-Operator-Token: <this>`. Unset (None) => open, for
        # dev clone-and-run. Set it for any public/exposed deployment.
        "operator_token": None,
    },
    "plugins": {
        "simulator": MOCK_SIMULATOR,
        "control_backend": MOCK_CONTROL,
        "cv_pipeline": MOCK_PIPELINE,
    },
    "simulator": {
        "project_dir": None,          # e.g. "C:/IPG/carmaker/win64-14.0.1/Examples"
        "ip": "127.0.0.1",
        "port": 2210,
        "update_rate": 100,
        # Demo convenience: on boot, auto-connect the simulator + start its
        # simulation + enable the sim camera so the feed is live on page load
        # (no manual "Connect IPG -> Start Sim"). Meant for the mock/demo.
        "auto_start": False,
    },
    "cv_pipeline": {
        "device": "cpu",
        "object_weights": "web/models/yolov5s.pt",   # resolved vs repo root
        "lane_weights": "web/models/yolopv2.pt",
    },
    "camera": {
        "enabled": True,
        "local_index": 0,
        "fps": 20,
    },
    "video": {
        "webrtc": True,
        "base64_fallback": True,
        "jpeg_quality": 80,
    },
    "safety": {
        "watchdog_timeout_ms": 500,
        "heartbeat_interval_ms": 200,
        "steering_limits": [-35, 35],
        "failsafe_brake": 100,
        "driver_policy": "first_come",   # or "explicit"
        # Free the driver slot after this long with no heartbeat/command, so an
        # AFK/closed-tab driver can't lock everyone out (public-demo self-heal).
        # Must be >> watchdog_timeout_ms. 0 disables auto-release.
        "driver_idle_release_ms": 15000,
    },
    "hardware": {
        "arduino_enabled": True,
        "baud_rate": 115200,
    },
}

# Config keys (dotted) whose values are filesystem paths to resolve vs repo root.
_PATH_KEYS = (
    "cv_pipeline.object_weights",
    "cv_pipeline.lane_weights",
    "simulator.project_dir",
)


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge ``override`` into a copy of ``base``."""
    out = copy.deepcopy(base)
    for key, val in (override or {}).items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def _coerce(text: str):
    """Best-effort scalar coercion for env-var string values."""
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("none", "null"):
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text


def _env_overrides() -> dict:
    """Build a nested override dict from ``RDS_SECTION__KEY`` env vars."""
    overrides: dict = {}
    for env_key, raw in os.environ.items():
        if not env_key.startswith(ENV_PREFIX):
            continue
        path = env_key[len(ENV_PREFIX):].lower().split("__")
        if not path or not path[0]:
            continue
        node = overrides
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = _coerce(raw)
    return overrides


def _resolve_paths(config: dict) -> None:
    """Resolve configured relative paths against the repo root, in place."""
    for dotted in _PATH_KEYS:
        section, _, key = dotted.partition(".")
        val = config.get(section, {}).get(key)
        if not val:
            continue
        p = Path(val)
        if not p.is_absolute():
            p = REPO_ROOT / p
        config[section][key] = str(p)


def _set(config: dict, section: str, key: str, value) -> None:
    config.setdefault(section, {})[key] = value


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Remote driving top-layer server",
    )
    parser.add_argument("--config", help="path to config.yaml", default=None)
    parser.add_argument("--host", help="bind host", default=None)
    parser.add_argument("--port", type=int, help="bind port", default=None)
    parser.add_argument(
        "--mock", action="store_true",
        help="force all plugins + serial to in-repo mocks",
    )
    parser.add_argument(
        "--no-camera", action="store_true", help="disable the camera thread",
    )
    parser.add_argument("--debug", action="store_true", help="Flask debug mode")
    return parser


def load_config(argv: Optional[list] = None) -> dict:
    """Assemble the effective config from all sources (see module docstring)."""
    parser = build_arg_parser()
    args, _unknown = parser.parse_known_args(argv)

    config = copy.deepcopy(DEFAULTS)

    # 1. config.yaml (explicit path, else repo-root config.yaml if present)
    cfg_path = Path(args.config) if args.config else REPO_ROOT / "config.yaml"
    if cfg_path.is_file():
        with open(cfg_path, "r", encoding="utf-8") as fh:
            file_cfg = yaml.safe_load(fh) or {}
        config = _deep_merge(config, file_cfg)
        logger.info("Loaded config from %s", cfg_path)
    elif args.config:
        logger.warning("Config file not found: %s (using defaults)", cfg_path)

    # 2. environment overrides
    config = _deep_merge(config, _env_overrides())

    # 3. CLI overrides
    if args.host is not None:
        _set(config, "server", "host", args.host)
    if args.port is not None:
        _set(config, "server", "port", args.port)
    if args.debug:
        _set(config, "server", "debug", True)
    if args.no_camera:
        _set(config, "camera", "enabled", False)
    if args.mock:
        config["plugins"] = {
            "simulator": MOCK_SIMULATOR,
            "control_backend": MOCK_CONTROL,
            "cv_pipeline": MOCK_PIPELINE,
        }
        _set(config, "hardware", "mock", True)

    config.setdefault("hardware", {}).setdefault("mock", False)
    config["_mock"] = bool(args.mock)
    config["_repo_root"] = str(REPO_ROOT)

    _resolve_paths(config)
    return config
