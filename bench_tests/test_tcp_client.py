import socketserver
import threading

import pytest

from test_support.tcp_client import (
    BridgeClient,
    BridgeProtocolError,
    BridgeRejected,
)


class _BridgeHandler(socketserver.StreamRequestHandler):
    def setup(self):
        super().setup()
        self.server.state["connections"] += 1
        self._write_lock = threading.Lock()
        self._event_stop = threading.Event()
        self._event_thread = threading.Thread(
            target=self._send_events, daemon=True
        )
        self._event_thread.start()

    def finish(self):
        self._event_stop.set()
        self._event_thread.join(timeout=1)
        super().finish()

    def _send_events(self):
        while not self._event_stop.is_set():
            state = self.server.state
            if state.get("stream_error"):
                message = f"EVT|ERROR|{state['stream_error']}"
            else:
                state["sequence"] += 1
                values = ";".join(
                    f"{name}={value}"
                    for name, value in state["io_values"].items()
                )
                message = f"EVT|SNAPSHOT|seq={state['sequence']};{values}"
            try:
                with self._write_lock:
                    self.wfile.write(message.encode("ascii") + b"\n")
                    self.wfile.flush()
            except OSError:
                self._event_stop.set()
                return
            self._event_stop.wait(0.02)

    def _send_response(self, response):
        with self._write_lock:
            self.wfile.write(response.encode("ascii") + b"\n")
            self.wfile.flush()

    def handle(self):
        while True:
            raw_command = self.rfile.readline(257)
            if not raw_command:
                return
            command = raw_command.decode("ascii").rstrip("\r\n")
            state = self.server.state

            if command == "PING":
                response = "OK|PONG|VT_IO|2"
            elif command == "CAPS":
                response = (
                    "OK|CAPS|protocol=2;candidate_channels=16;"
                    "digital_outputs=2;averages=2;sample_period_ms=100;"
                    "stream=push;snapshot=ro;system_variables=7"
                )
            elif command.startswith("GET|SYSVAR|"):
                _, _, namespace, name = command.split("|", 3)
                key = (namespace, name)
                if key in state["system_variables"]:
                    response = f"OK|INT|{state['system_variables'][key]}"
                else:
                    response = "ERR|SYSVAR_NOT_ALLOWLISTED"
            elif command.startswith("SET|SYSVAR|"):
                _, _, namespace, name, raw_value = command.split("|", 4)
                key = (namespace, name)
                value = int(raw_value)
                if key not in state["system_variable_writes"]:
                    response = "ERR|SYSVAR_READ_ONLY"
                elif value not in state["system_variable_writes"][key]:
                    response = "ERR|SYSVAR_VALUE_NOT_ALLOWED"
                else:
                    state["system_variables"][key] = value
                    response = f"OK|INT|{value}"
            elif command == "GET|SNAPSHOT":
                values = ";".join(
                    f"{name}={value}"
                    for name, value in state["io_values"].items()
                )
                response = f"OK|SNAPSHOT|seq={state['sequence']};{values}"
            elif command.startswith("GET|IO|"):
                _, _, channel, property_name = command.split("|", 3)
                key = f"{channel}::{property_name}"
                value = state["io_values"].get(key)
                if value is None:
                    response = "ERR|IO_NOT_AVAILABLE"
                elif property_name == "Avg":
                    response = f"OK|FLOAT|{value}"
                else:
                    response = f"OK|INT|{value}"
            elif command.startswith("SET|IO|"):
                _, _, channel, raw_value = command.split("|", 3)
                key = f"{channel}::DigitalOutput"
                if key not in state["io_values"] or raw_value not in ("0", "1"):
                    response = "ERR|IO_NOT_AVAILABLE"
                else:
                    state["io_values"][key] = int(raw_value)
                    response = f"OK|INT|{raw_value}"
            else:
                response = "ERR|UNKNOWN_COMMAND"

            self._send_response(response)


class _BridgeServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


@pytest.fixture
def bridge_server():
    server = _BridgeServer(("127.0.0.1", 0), _BridgeHandler)
    server.state = {
        "connections": 0,
        "sequence": 0,
        "io_values": {
            "DI_1::DigitalOutput": 0,
            "AI_1::Avg": 0.0,
            "AI_2::Avg": 0.0,
            "DI_2::DigitalOutput": 1,
        },
        "system_variables": {
            ("SubsystemA", "ReadOnlyState"): 0,
            ("SubsystemB", "Counter"): 0,
            ("SubsystemC", "Status"): 1,
            ("SubsystemD", "Mode"): 6,
            ("Control", "Request"): 0,
            ("Power", "Mode"): 0,
            ("Engine", "Speed"): 1000,
        },
        "system_variable_writes": {
            ("Control", "Request"): {0, 1, 2},
            ("Power", "Mode"): {1},
            ("Engine", "Speed"): {0},
        },
    }
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)


def test_client_reads_capabilities_and_measurements(bridge_server):
    with BridgeClient(
        host="127.0.0.1", port=bridge_server.server_address[1]
    ) as client:
        client.ping()
        capabilities = client.get_capabilities()

        assert capabilities == {
            "protocol": "2",
            "candidate_channels": "16",
            "digital_outputs": "2",
            "averages": "2",
            "sample_period_ms": "100",
            "stream": "push",
            "snapshot": "ro",
            "system_variables": "7",
        }
        assert (
            client.read_io_value("DI_1", "DigitalOutput")
            == 0
        )
        assert client.read_io_value("AI_1", "Avg") == 0.0
        assert client.read_io_value("AI_2", "Avg") == 0.0
        snapshot = client.read_io_snapshot()
        assert snapshot.sequence > 0
        assert snapshot.values == {
            "DI_1::DigitalOutput": 0,
            "AI_1::Avg": 0.0,
            "AI_2::Avg": 0.0,
            "DI_2::DigitalOutput": 1,
        }

    assert bridge_server.state["connections"] == 1


def test_allowlisted_system_variables_can_be_read_and_written(bridge_server):
    with BridgeClient(
        host="127.0.0.1", port=bridge_server.server_address[1]
    ) as client:
        assert client.read_system_variable("SubsystemC", "Status") == 1
        assert client.read_system_variable("SubsystemA", "ReadOnlyState") == 0
        assert client.set_system_variable("Power", "Mode", 1) == 1
        assert client.set_system_variable("Engine", "Speed", 0) == 0
        assert client.set_system_variable("Control", "Request", 2) == 2
        assert client.read_system_variable("Control", "Request") == 2


def test_system_variable_api_rejects_unknown_and_read_only_variables(bridge_server):
    with BridgeClient(
        host="127.0.0.1", port=bridge_server.server_address[1]
    ) as client:
        with pytest.raises(BridgeRejected):
            client.read_system_variable("UNLISTED", "Anything")
        with pytest.raises(BridgeRejected):
            client.set_system_variable("SubsystemA", "ReadOnlyState", 1)
        with pytest.raises(BridgeRejected):
            client.set_system_variable("Engine", "Speed", 1)


def test_digital_output_read_write(bridge_server):
    with BridgeClient(
        host="127.0.0.1", port=bridge_server.server_address[1]
    ) as client:
        assert client.read_io_value("DI_2", "DigitalOutput") == 1
        assert client.set_digital_output("DI_2", 0) == 0
        assert client.read_io_value("DI_2", "DigitalOutput") == 0

    assert bridge_server.state["io_values"]["DI_2::DigitalOutput"] == 0


@pytest.mark.parametrize("value", [-1, 2, 0.5, "1"])
def test_digital_output_rejects_non_binary_values(bridge_server, value):
    with BridgeClient(
        host="127.0.0.1", port=bridge_server.server_address[1]
    ) as client:
        with pytest.raises(ValueError, match="0 or 1"):
            client.set_digital_output("DI_2", value)


def test_io_output_can_be_set_and_released(bridge_server):
    with BridgeClient(
        host="127.0.0.1",
        port=bridge_server.server_address[1],
    ) as client:
        assert client.set_digital_output("DI_2", 0) == 0
        assert client.read_io_value("DI_2", "DigitalOutput") == 0
        assert client.set_digital_output("DI_2", 1) == 1

    assert bridge_server.state["connections"] == 1


def test_bridge_rejection_is_explicit(bridge_server):
    with BridgeClient(
        host="127.0.0.1", port=bridge_server.server_address[1]
    ) as client:
        with pytest.raises(BridgeRejected, match="UNKNOWN_COMMAND"):
            client._request("GET|NOT_ALLOWLISTED")


def test_capl_stream_errors_are_reported_to_python(bridge_server):
    bridge_server.state["stream_error"] = "SAMPLE_FAILED|AI_1|Avg|4"
    with BridgeClient(
        host="127.0.0.1", port=bridge_server.server_address[1]
    ) as client:
        with pytest.raises(BridgeProtocolError, match="CANoe CAPL reported"):
            client.read_io_snapshot()


def test_io_monitor_polls_and_stops_on_event(bridge_server):
    stop_event = threading.Event()
    snapshots = []

    def collect(snapshot):
        snapshots.append(snapshot)
        if len(snapshots) == 2:
            stop_event.set()

    with BridgeClient(
        host="127.0.0.1", port=bridge_server.server_address[1]
    ) as client:
        client.monitor_io(collect, stop_event, interval_s=0.001)

    assert len(snapshots) == 2
    assert snapshots[0].values["DI_1::DigitalOutput"] == 0
    assert snapshots[0].values["AI_1::Avg"] == 0.0
