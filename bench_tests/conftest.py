import os

import pytest

from test_support.diagnostics import DiagnosticClient, VectorCanConfig
from test_support.power_supply import PowerSupplyClient, PowerSupplyConfig
from test_support.tcp_client import BridgeClient, BridgeError
from test_support.tcp_client_bidirectional import (
    BridgeClient as LoggingBridgeClient,
    close_logging,
    setup_logging,
)


def _require_hardware():
    if os.environ.get("TEST_RUN_HW") != "1":
        pytest.skip(
            "Set TEST_RUN_HW=1 after preparing the bench and starting the CANoe measurement."
        )


@pytest.fixture
def live_bridge():
    _require_hardware()
    client = BridgeClient.from_environment()
    try:
        client.ping()
    except BridgeError as exc:
        client.close()
        pytest.fail(
            f"Cannot reach the CANoe CAPL bridge: {exc}. "
            "Check that the node is compiled, the measurement is running, and port 50051 is available.",
            pytrace=False,
        )
    try:
        yield client
    finally:
        client.close()


@pytest.fixture(scope="module")
def live_tcp_bridge():
    _require_hardware()
    client = LoggingBridgeClient.from_environment()
    log_path = setup_logging()
    print(f"TCP bridge log: {log_path}")
    try:
        client.ping()
    except BridgeError as exc:
        client.close()
        close_logging()
        pytest.fail(
            f"Cannot reach the CANoe CAPL bridge: {exc}. "
            "Check that the node is compiled, the measurement is running, and port 50051 is available.",
            pytrace=False,
        )
    try:
        yield client
    finally:
        client.close()
        close_logging()


@pytest.fixture
def live_diagnostics():
    _require_hardware()
    config = VectorCanConfig.from_environment()
    if config.dbc_path is None:
        pytest.fail(
            "Set TEST_DBC_PATH to the bench ECU's DBC to decode CAN messages.",
            pytrace=False,
        )
    with DiagnosticClient(config) as client:
        yield client


@pytest.fixture
def live_power_supply():
    _require_hardware()
    config = PowerSupplyConfig.from_environment()
    with PowerSupplyClient(config) as client:
        yield client
