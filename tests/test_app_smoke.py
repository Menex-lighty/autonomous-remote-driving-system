import pytest

from web.app import create_app
from web.config import load_config


@pytest.fixture
def app_ctx():
    cfg = load_config(["--mock", "--no-camera"])
    cfg["video"]["webrtc"] = False  # keep tests off the aiortc loop thread
    app, socketio, ctx = create_app(cfg)
    return app, socketio, ctx


def test_create_app_and_routes(app_ctx):
    app, socketio, ctx = app_ctx
    assert socketio.async_mode == "threading"
    assert [s.mode for s in ctx.plugin_statuses] == ["mock", "mock", "mock"]

    client = app.test_client()
    assert client.get("/").status_code == 200
    assert client.get("/control").status_code == 200

    status = client.get("/api/system/status").get_json()
    assert status["mock"] is True
    assert len(status["plugins"]) == 3

    cfg = client.get("/api/config/client").get_json()
    assert cfg["steering_limits"] == [-35, 35]


def test_socketio_control_flow(app_ctx):
    app, socketio, ctx = app_ctx
    client = socketio.test_client(app)
    assert client.is_connected()
    client.get_received()  # drain the connect burst

    # Become driver, then send a valid (clampable) command.
    client.emit("take_control")
    client.emit("control_change", {"steering": 999})
    received = client.get_received()
    names = [r["name"] for r in received]
    # steering was clamped and broadcast back
    updates = [r for r in received if r["name"] == "control_update"]
    assert updates, names
    assert updates[-1]["args"][0]["steering"] == 35


def test_socketio_non_driver_denied(app_ctx):
    app, socketio, ctx = app_ctx
    driver = socketio.test_client(app)
    spectator = socketio.test_client(app)
    driver.get_received()
    spectator.get_received()

    # driver claims the slot
    driver.emit("take_control")
    driver.get_received()

    # spectator is refused
    spectator.emit("control_change", {"steering": 10})
    received = spectator.get_received()
    denied = [r for r in received if r["name"] == "control_denied"]
    assert denied
    assert denied[0]["args"][0]["reason"] == "not_driver"


def test_socketio_estop_blocks_driver(app_ctx):
    app, socketio, ctx = app_ctx
    client = socketio.test_client(app)
    client.get_received()
    client.emit("take_control")
    client.get_received()

    client.emit("emergency_stop")
    client.get_received()
    client.emit("control_change", {"accelerator": 50})
    denied = [r for r in client.get_received() if r["name"] == "control_denied"]
    assert denied and denied[0]["args"][0]["reason"] == "estop"
