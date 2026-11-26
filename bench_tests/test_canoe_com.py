import os

import pytest


pytestmark = pytest.mark.canoe

DEFAULT_CANOE_CONFIG = r"C:\HIL\CANoe\VehicleBench.cfg"


def test_attached_canoe_configuration_is_vehicle_cfg(record_property):
    if os.environ.get("TEST_CANOE_COM") != "1":
        pytest.skip("Set TEST_CANOE_COM=1 to attach to an already-running CANoe instance.")

    try:
        import pythoncom
        from win32com.client import GetActiveObject
    except ImportError:
        pytest.fail(
            "CANoe COM smoke test requires pywin32; install requirements.txt.",
            pytrace=False,
        )

    try:
        app = GetActiveObject("CANoe.Application")
    except pythoncom.com_error as exc:
        pytest.fail(
            f"Could not attach to a running CANoe COM server: {exc}",
            pytrace=False,
        )

    active_config = str(app.Configuration.FullName)
    measurement_running = bool(app.Measurement.Running)
    expected_config = os.environ.get("TEST_CANOE_CONFIG", DEFAULT_CANOE_CONFIG)
    active_config_key = os.path.normcase(os.path.normpath(os.path.abspath(active_config)))
    expected_config_key = os.path.normcase(os.path.normpath(os.path.abspath(expected_config)))

    record_property("canoe_configuration", active_config)
    record_property("canoe_measurement_running", measurement_running)
    print(f"CANoe configuration: {active_config}")
    print(f"CANoe measurement running: {measurement_running}")

    assert active_config_key == expected_config_key, (
        f"Expected CANoe config {expected_config!r}, got {active_config!r}"
    )
