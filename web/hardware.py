"""Serial / Arduino hardware layer.

Extracted verbatim (behaviour-preserving) from the original ``app.py`` and
extended with a mock mode: when ``ArduinoManager(mock=True)`` is used, the
manager advertises a single ``MOCK0`` port backed by :class:`MockSerial`, so
the full command path can be exercised with no hardware attached.
"""
from __future__ import annotations

import logging
import threading
import time

import serial
import serial.tools.list_ports

logger = logging.getLogger(__name__)


class MockSerial:
    """Stand-in for ``serial.Serial`` used in mock mode / tests."""

    def __init__(self, port_name="MOCK0"):
        self.port_name = port_name
        logger.info("Using MockSerial on %s", port_name)

    def write(self, data):
        logger.debug("MockSerial(%s) write: %r", self.port_name, data)

    def flush(self):
        pass

    def close(self):
        logger.info("MockSerial(%s) closed", self.port_name)

    def reset_input_buffer(self):
        pass

    def readline(self):
        return b""


class ArduinoConnection:
    """A connection to a single Arduino (real or mock)."""

    def __init__(self, port_name, baud_rate=115200, timeout=1, mock=False):
        self.port_name = port_name
        self.baud_rate = baud_rate
        self.timeout = timeout
        self.mock = mock
        self.serial = None
        self.connected = False
        self.last_data = ""
        self.role = None  # e.g. 'steering', 'motor', 'sensors'

    def connect(self) -> bool:
        try:
            if self.mock:
                self.serial = MockSerial(self.port_name)
            else:
                self.serial = serial.Serial(
                    self.port_name, self.baud_rate, timeout=self.timeout
                )
                time.sleep(1)  # allow the connection to stabilise
            self.serial.reset_input_buffer()
            self.connected = True
            logger.info("Connected to Arduino on %s", self.port_name)
            return True
        except Exception as e:  # noqa: BLE001
            logger.error("Failed to connect to Arduino on %s: %s", self.port_name, e)
            self.connected = False
            return False

    def disconnect(self):
        if self.serial:
            try:
                self.serial.close()
                logger.info("Disconnected from Arduino on %s", self.port_name)
            except Exception as e:  # noqa: BLE001
                logger.error("Error disconnecting from %s: %s", self.port_name, e)
            finally:
                self.connected = False
                self.serial = None

    def send_command(self, command) -> bool:
        if not self.serial or not self.connected:
            logger.warning("Cannot send to %s: not connected", self.port_name)
            return False
        try:
            if not command.endswith("\n"):
                command += "\n"
            self.serial.write(command.encode())
            self.serial.flush()
            logger.debug("Sent to %s: %s", self.port_name, command.strip())
            return True
        except Exception as e:  # noqa: BLE001
            logger.error("Error sending to %s: %s", self.port_name, e)
            self.connected = False
            return False

    def read_data(self):
        if not self.serial or not self.connected:
            return None
        try:
            raw_data = self.serial.readline()
            if raw_data:
                try:
                    data = raw_data.decode("utf-8").strip()
                    self.last_data = data
                    return data
                except UnicodeDecodeError:
                    hex_data = " ".join(f"0x{b:02X}" for b in raw_data)
                    self.last_data = f"Binary data: {hex_data}"
                    return self.last_data
        except Exception as e:  # noqa: BLE001
            logger.error("Error reading from %s: %s", self.port_name, e)
            self.connected = False
        return None

    def __str__(self):
        role_str = f" ({self.role})" if self.role else ""
        state = "Connected" if self.connected else "Disconnected"
        return f"Arduino on {self.port_name}{role_str} - {state}"


class ArduinoManager:
    """Manager for multiple Arduino connections."""

    def __init__(self, socketio=None, mock=False, baud_rate=115200):
        self.connections = {}  # port_name -> ArduinoConnection
        self.stop_event = threading.Event()
        self.read_thread = None
        self.socketio = socketio
        self.mock = mock
        self.baud_rate = baud_rate

    def scan_ports(self):
        if self.mock:
            return ["MOCK0"]
        ports = list(serial.tools.list_ports.comports())
        return [p.device for p in ports]

    def connect_all(self) -> int:
        available_ports = self.scan_ports()
        logger.info("Available ports: %s", available_ports)
        for port in available_ports:
            if port not in self.connections:
                arduino = ArduinoConnection(
                    port, baud_rate=self.baud_rate, mock=self.mock
                )
                if arduino.connect():
                    self.connections[port] = arduino
        return len(self.connections)

    def connect_to(self, port_name, role=None) -> bool:
        if port_name in self.connections:
            if role:
                self.connections[port_name].role = role
            return True
        arduino = ArduinoConnection(
            port_name, baud_rate=self.baud_rate, mock=self.mock
        )
        if arduino.connect():
            arduino.role = role
            self.connections[port_name] = arduino
            return True
        return False

    def disconnect_all(self):
        for arduino in self.connections.values():
            arduino.disconnect()
        self.connections = {}

    def disconnect_from(self, port_name) -> bool:
        if port_name in self.connections:
            self.connections[port_name].disconnect()
            del self.connections[port_name]
            return True
        return False

    def send_command_all(self, command):
        for arduino in self.connections.values():
            arduino.send_command(command)

    def send_command_to(self, port_name, command) -> bool:
        if port_name in self.connections:
            return self.connections[port_name].send_command(command)
        return False

    def send_command_by_role(self, role, command) -> bool:
        success = False
        for arduino in self.connections.values():
            if arduino.role == role:
                if arduino.send_command(command):
                    success = True
        return success

    def start_read_thread(self) -> bool:
        if self.read_thread is None or not self.read_thread.is_alive():
            self.stop_event.clear()
            self.read_thread = threading.Thread(
                target=self._read_thread_func, daemon=True
            )
            self.read_thread.start()
            logger.info("Arduino read thread started")
            return True
        return False

    def stop_read_thread(self):
        self.stop_event.set()
        if self.read_thread:
            self.read_thread.join(timeout=1.0)
            self.read_thread = None
            logger.info("Arduino read thread stopped")

    def _read_thread_func(self):
        while not self.stop_event.is_set():
            for port, arduino in list(self.connections.items()):
                data = arduino.read_data()
                if data:
                    logger.info("Received from %s: %s", port, data)
                    if self.socketio:
                        self.socketio.emit("arduino_response", {
                            "data": data,
                            "port": port,
                            "role": arduino.role,
                        })
            time.sleep(0.01)

    def get_status(self) -> dict:
        return {
            port: {
                "connected": arduino.connected,
                "role": arduino.role,
                "last_data": arduino.last_data,
            }
            for port, arduino in self.connections.items()
        }

    def get_connection_by_role(self, role):
        return [a for a in self.connections.values() if a.role == role]
