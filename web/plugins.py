"""Config-driven plugin loader with graceful degradation.

A plugin is named by a ``"module.path:ClassName"`` spec string in config. The
loader imports it, instantiates it (passing the plugin's config section), and
checks it against the expected :mod:`web.interfaces` protocol. If *anything*
goes wrong -- missing module (e.g. the user's ``common`` package isn't present),
bad spec, constructor error -- it logs the reason and falls back to the given
mock implementation instead of crashing the server.

The outcome of every load is recorded in :data:`PluginStatus` so the web layer
can surface it via ``/api/system/status`` and a UI banner.
"""
from __future__ import annotations

import importlib
import logging
import traceback
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)


@dataclass
class PluginStatus:
    """Result of loading one plugin."""

    name: str            # logical name, e.g. "simulator"
    spec: str            # the spec that was requested
    loaded_spec: str     # the spec actually instantiated (may be the fallback)
    mode: str            # "real" | "mock" | "degraded"
    reason: Optional[str] = None  # why it degraded, if it did

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "requested": self.spec,
            "loaded": self.loaded_spec,
            "mode": self.mode,
            "reason": self.reason,
        }


def _instantiate(spec: str, section: dict) -> Any:
    """Import ``module:Class`` and instantiate with the config section.

    Tries ``cls(config=section)`` first (the documented convention), then falls
    back to ``cls(**section)`` for classes that take explicit kwargs (e.g. the
    existing ``IPGCarMakerInterface(project_dir=..., ip=..., ...)``), then a
    bare ``cls()``.
    """
    if ":" not in spec:
        raise ValueError(f"plugin spec must be 'module:Class', got {spec!r}")
    module_path, _, class_name = spec.partition(":")
    module = importlib.import_module(module_path)
    cls = getattr(module, class_name)

    section = section or {}
    try:
        return cls(config=section)
    except TypeError:
        pass
    try:
        return cls(**section)
    except TypeError:
        return cls()


def load_plugin(
    name: str,
    spec: str,
    contract: type,
    section: dict,
    fallback_spec: str,
) -> tuple[Any, PluginStatus]:
    """Load ``spec``; on any failure fall back to ``fallback_spec`` (a mock).

    Returns ``(instance, PluginStatus)``. The fallback is assumed to be an
    in-repo mock that cannot itself fail; if it somehow does, the exception
    propagates (that is a bug in this repo, not user config).
    """
    is_fallback = spec == fallback_spec
    try:
        instance = _instantiate(spec, section)
        if not isinstance(instance, contract):
            logger.warning(
                "Plugin %r (%s) does not fully satisfy %s -- continuing anyway "
                "(duck-typed). Missing methods will fail at call time.",
                name, spec, contract.__name__,
            )
        mode = "mock" if is_fallback else "real"
        logger.info("Loaded %s plugin: %s (%s)", name, spec, mode)
        return instance, PluginStatus(name, spec, spec, mode)
    except Exception as exc:  # noqa: BLE001 - deliberately broad: never crash boot
        reason = f"{type(exc).__name__}: {exc}"
        logger.error("Failed to load %s plugin %r: %s", name, spec, reason)
        logger.debug("%s", traceback.format_exc())
        if is_fallback:
            # The mock itself failed -- that's a real bug, don't hide it.
            raise
        logger.warning("Falling back to mock for %s: %s", name, fallback_spec)
        instance = _instantiate(fallback_spec, section)
        return instance, PluginStatus(
            name, spec, fallback_spec, "degraded", reason
        )
