import os
from pathlib import Path

from web.config import REPO_ROOT, load_config


def test_defaults_without_config_file():
    cfg = load_config([])
    assert cfg["server"]["host"] == "127.0.0.1"
    assert cfg["server"]["port"] == 5000
    # plugins default to the in-repo mocks
    assert cfg["plugins"]["simulator"].startswith("web.mocks.")
    assert cfg["plugins"]["cv_pipeline"].startswith("web.mocks.")


def test_cli_overrides():
    cfg = load_config(["--host", "0.0.0.0", "--port", "6001", "--no-camera"])
    assert cfg["server"]["host"] == "0.0.0.0"
    assert cfg["server"]["port"] == 6001
    assert cfg["camera"]["enabled"] is False


def test_mock_flag_forces_mock_plugins():
    cfg = load_config(["--mock"])
    assert cfg["plugins"]["simulator"] == "web.mocks.simulator:MockSimulator"
    assert cfg["hardware"]["mock"] is True
    assert cfg["_mock"] is True


def test_env_override(monkeypatch):
    monkeypatch.setenv("RDS_SERVER__PORT", "6000")
    cfg = load_config([])
    assert cfg["server"]["port"] == 6000


def test_relative_paths_resolved_against_repo_root():
    cfg = load_config([])
    obj = Path(cfg["cv_pipeline"]["object_weights"])
    assert obj.is_absolute()
    assert str(obj).startswith(str(REPO_ROOT))
    assert obj.name == "yolov5s.pt"
