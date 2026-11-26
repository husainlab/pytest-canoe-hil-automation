"""Shared CANoe, CAN, UDS, PyVISA power supply, and pytest support for ECU HIL suites."""

import os
from pathlib import Path


_REPO_ROOT = Path(__file__).resolve().parents[1]

_BENCH_DEFAULTS = {
    "TEST_VECTOR_APP": "CANoe",
    "TEST_CAN_CHANNEL": "0",
    "TEST_RUN_HW": "1",
    "TEST_ALLOW_CAN_COMMANDS": "1",
    "TEST_ALLOW_DID_WRITES": "1",
    "TEST_ALLOW_POWER_CONTROL": "1",
    "TEST_TCP_HOST": "127.0.0.1",
    "TEST_TCP_PORT": "50051",
    "TEST_VISA_RESOURCE": "TCPIP0::192.168.1.50::inst0::INSTR",
    "TEST_PSU_CHANNEL": "1",
    "TEST_PSU_CURRENT_LIMIT_A": "5.0",
    "TEST_DBC_PATH": str(
        _REPO_ROOT / "database" / "example_communication_matrix.dbc"
    ),
    "TEST_IPC_DBC_PATH": str(
        _REPO_ROOT / "database" / "example_ipc_matrix.dbc"
    ),
}

for _name, _value in _BENCH_DEFAULTS.items():
    os.environ.setdefault(_name, _value)
