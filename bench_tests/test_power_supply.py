"""Unit and live bench tests for the PyVISA SCPI power supply client."""

import os

import pytest

from test_support.power_supply import PowerSupplyClient, PowerSupplyConfig


class _FakeInstrument:
    def __init__(self) -> None:
        self.writes: list[str] = []
        self.queries: list[str] = []
        self.timeout = None
        self.closed = False
        self.voltage = 0.0
        self.current = 0.45
        self.output_on = False
        self.idn = "Example Instruments,PSU-3000,SN001,1.0.0"

    def write(self, command: str) -> None:
        self.writes.append(command)
        if command.startswith("VOLT "):
            self.voltage = float(command.split()[1])
        elif command == "OUTP ON":
            self.output_on = True
        elif command == "OUTP OFF":
            self.output_on = False

    def query(self, command: str) -> str:
        self.queries.append(command)
        if command == "*IDN?":
            return f"{self.idn}\n"
        if command == "MEAS:VOLT?":
            return f"{self.voltage if self.output_on else 0.0:.3f}\n"
        if command == "MEAS:CURR?":
            return f"{self.current if self.output_on else 0.0:.3f}\n"
        raise AssertionError(f"Unexpected SCPI query: {command!r}")

    def close(self) -> None:
        self.closed = True


class _FakeResourceManager:
    def __init__(self, instrument: _FakeInstrument) -> None:
        self.instrument = instrument
        self.opened: list[str] = []
        self.closed = False

    def open_resource(self, resource_name: str) -> _FakeInstrument:
        self.opened.append(resource_name)
        return self.instrument

    def close(self) -> None:
        self.closed = True


def test_power_supply_config_reads_environment(monkeypatch):
    monkeypatch.setenv("TEST_VISA_RESOURCE", "TCPIP0::10.0.0.20::inst0::INSTR")
    monkeypatch.setenv("TEST_PSU_CHANNEL", "2")
    monkeypatch.setenv("TEST_VISA_TIMEOUT_MS", "3500")
    monkeypatch.setenv("TEST_PSU_MAX_VOLTAGE_V", "18.0")
    monkeypatch.setenv("TEST_PSU_CURRENT_LIMIT_A", "3.5")
    monkeypatch.setenv("TEST_ALLOW_POWER_CONTROL", "1")

    config = PowerSupplyConfig.from_environment()

    assert config == PowerSupplyConfig(
        resource_name="TCPIP0::10.0.0.20::inst0::INSTR",
        channel=2,
        timeout_ms=3500,
        voltage_limit_v=18.0,
        current_limit_a=3.5,
        allow_power_control=True,
    )


def test_power_supply_config_requires_resource_name(monkeypatch):
    monkeypatch.delenv("TEST_VISA_RESOURCE", raising=False)

    with pytest.raises(ValueError, match="TEST_VISA_RESOURCE"):
        PowerSupplyConfig.from_environment()


def test_power_supply_set_voltage_requires_opt_in():
    instrument = _FakeInstrument()
    rm = _FakeResourceManager(instrument)
    config = PowerSupplyConfig(
        resource_name="TCPIP0::127.0.0.1::inst0::INSTR",
        allow_power_control=False,
    )

    with PowerSupplyClient(config, resource_manager=rm) as psu:
        with pytest.raises(RuntimeError, match="TEST_ALLOW_POWER_CONTROL"):
            psu.set_voltage(12.0)

    assert instrument.writes == []


@pytest.mark.parametrize("voltage", [-0.5, 16.5, float("nan")])
def test_power_supply_rejects_out_of_range_voltage(voltage):
    instrument = _FakeInstrument()
    rm = _FakeResourceManager(instrument)
    config = PowerSupplyConfig(
        resource_name="TCPIP0::127.0.0.1::inst0::INSTR",
        allow_power_control=True,
    )

    with PowerSupplyClient(config, resource_manager=rm) as psu:
        with pytest.raises(ValueError, match="voltage_v"):
            psu.set_voltage(voltage)


def test_power_supply_sets_voltage_current_and_reads_measurements():
    instrument = _FakeInstrument()
    rm = _FakeResourceManager(instrument)
    config = PowerSupplyConfig(
        resource_name="TCPIP0::127.0.0.1::inst0::INSTR",
        channel=2,
        current_limit_a=4.0,
        allow_power_control=True,
    )

    with PowerSupplyClient(config, resource_manager=rm) as psu:
        assert psu.identify() == instrument.idn
        measured_v = psu.set_voltage(12.0)
        measured_a = psu.read_current()

    assert rm.opened == ["TCPIP0::127.0.0.1::inst0::INSTR"]
    assert instrument.timeout == 2000
    assert instrument.closed is True
    assert rm.closed is False
    assert measured_v == pytest.approx(12.0)
    assert measured_a == pytest.approx(0.45)
    assert instrument.writes == [
        "INST:NSEL 2",
        "CURR 4.000",
        "VOLT 12.000",
        "OUTP ON",
        "INST:NSEL 2",
        "INST:NSEL 2",
    ]


def test_power_supply_power_cycle_turns_off_then_restores_12v(monkeypatch):
    instrument = _FakeInstrument()
    rm = _FakeResourceManager(instrument)
    sleeps: list[float] = []
    monkeypatch.setattr("test_support.power_supply.time.sleep", sleeps.append)
    config = PowerSupplyConfig(
        resource_name="TCPIP0::127.0.0.1::inst0::INSTR",
        allow_power_control=True,
    )

    with PowerSupplyClient(config, resource_manager=rm) as psu:
        result = psu.power_cycle(off_duration_s=1.0, settle_s=1.2, nominal_v=12.0)

    assert sleeps == [1.0, 1.2]
    assert result["target_voltage_v"] == 12.0
    assert result["measured_voltage_v"] == pytest.approx(12.0)
    assert "OUTP OFF" in instrument.writes
    assert "OUTP ON" in instrument.writes


@pytest.mark.hardware
@pytest.mark.power
def test_live_power_supply_identification_and_voltage_read(live_power_supply):
    if os.environ.get("TEST_ALLOW_POWER_CONTROL") != "1":
        pytest.skip("Set TEST_ALLOW_POWER_CONTROL=1 for live power supply verification.")

    idn = live_power_supply.identify()
    voltage = live_power_supply.read_voltage()
    assert idn
    assert voltage >= 0.0
    print(f"PSU *IDN? -> {idn}; MEAS:VOLT? -> {voltage:.3f} V")
