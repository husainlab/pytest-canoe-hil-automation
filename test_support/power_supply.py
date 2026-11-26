"""SCPI programmable power supply client powered by PyVISA."""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from types import TracebackType
from typing import Any


@dataclass(frozen=True)
class PowerSupplyConfig:
    resource_name: str
    visa_library: str = ""
    channel: int = 1
    timeout_ms: int = 2000
    voltage_limit_v: float = 16.0
    current_limit_a: float = 5.0
    allow_power_control: bool = False

    def __post_init__(self) -> None:
        if not self.resource_name.strip():
            raise ValueError("resource_name must not be empty")
        if self.channel < 1:
            raise ValueError("channel must be >= 1")
        if self.timeout_ms <= 0:
            raise ValueError("timeout_ms must be a positive integer")
        if not math.isfinite(self.voltage_limit_v) or self.voltage_limit_v <= 0:
            raise ValueError("voltage_limit_v must be positive and finite")
        if not math.isfinite(self.current_limit_a) or self.current_limit_a <= 0:
            raise ValueError("current_limit_a must be positive and finite")

    @classmethod
    def from_environment(cls) -> PowerSupplyConfig:
        resource_name = os.environ.get("TEST_VISA_RESOURCE")
        if not resource_name or not resource_name.strip():
            raise ValueError(
                "Set TEST_VISA_RESOURCE to the VISA resource string of the "
                "bench power supply."
            )

        try:
            channel = int(os.environ.get("TEST_PSU_CHANNEL", "1"), 10)
            timeout_ms = int(os.environ.get("TEST_VISA_TIMEOUT_MS", "2000"), 10)
            voltage_limit_v = float(
                os.environ.get("TEST_PSU_MAX_VOLTAGE_V", "16.0")
            )
            current_limit_a = float(
                os.environ.get("TEST_PSU_CURRENT_LIMIT_A", "5.0")
            )
        except ValueError as exc:
            raise ValueError(
                "TEST_PSU_CHANNEL, TEST_VISA_TIMEOUT_MS, TEST_PSU_MAX_VOLTAGE_V, "
                "and TEST_PSU_CURRENT_LIMIT_A must be valid numeric values."
            ) from exc

        return cls(
            resource_name=resource_name.strip(),
            visa_library=os.environ.get("TEST_VISA_LIBRARY", "").strip(),
            channel=channel,
            timeout_ms=timeout_ms,
            voltage_limit_v=voltage_limit_v,
            current_limit_a=current_limit_a,
            allow_power_control=os.environ.get("TEST_ALLOW_POWER_CONTROL") == "1",
        )


class PowerSupplyClient:
    """Control a bench DC power supply over PyVISA using SCPI commands."""

    def __init__(
        self,
        config: PowerSupplyConfig,
        resource_manager: Any | None = None,
    ) -> None:
        self.config = config
        self._injected_rm = resource_manager
        self._rm: Any | None = None
        self._instrument: Any | None = None

    def __enter__(self) -> PowerSupplyClient:
        if self._injected_rm is not None:
            rm = self._injected_rm
        else:
            import pyvisa

            rm = (
                pyvisa.ResourceManager(self.config.visa_library)
                if self.config.visa_library
                else pyvisa.ResourceManager()
            )
        self._rm = rm
        try:
            instrument = rm.open_resource(self.config.resource_name)
            instrument.timeout = self.config.timeout_ms
            self._instrument = instrument
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        instrument = self._instrument
        rm = self._rm
        self._instrument = None
        self._rm = None
        try:
            if instrument is not None:
                instrument.close()
        finally:
            if rm is not None and self._injected_rm is None:
                rm.close()

    def identify(self) -> str:
        return str(self._require_open().query("*IDN?")).strip()

    def set_voltage(
        self, voltage_v: float, current_limit_a: float | None = None
    ) -> float:
        if not self.config.allow_power_control:
            raise RuntimeError(
                "Power supply control is disabled; set TEST_ALLOW_POWER_CONTROL=1 "
                "for an explicitly authorized test."
            )
        if not math.isfinite(voltage_v) or not 0.0 <= voltage_v <= self.config.voltage_limit_v:
            raise ValueError(
                f"voltage_v must be between 0 and {self.config.voltage_limit_v:g} V"
            )
        limit_a = (
            self.config.current_limit_a
            if current_limit_a is None
            else current_limit_a
        )
        if not math.isfinite(limit_a) or limit_a <= 0:
            raise ValueError("current_limit_a must be positive and finite")

        instrument = self._require_open()
        instrument.write(f"INST:NSEL {self.config.channel}")
        if voltage_v == 0.0:
            instrument.write("VOLT 0.000")
            instrument.write("OUTP OFF")
        else:
            instrument.write(f"CURR {limit_a:.3f}")
            instrument.write(f"VOLT {voltage_v:.3f}")
            instrument.write("OUTP ON")
        return self.read_voltage()

    def read_voltage(self) -> float:
        instrument = self._require_open()
        instrument.write(f"INST:NSEL {self.config.channel}")
        raw = str(instrument.query("MEAS:VOLT?")).strip()
        try:
            value = float(raw)
        except ValueError as exc:
            raise RuntimeError(
                f"Non-numeric MEAS:VOLT? response from power supply: {raw!r}"
            ) from exc
        if not math.isfinite(value):
            raise RuntimeError(
                f"Non-finite MEAS:VOLT? response from power supply: {value}"
            )
        return value

    def read_current(self) -> float:
        instrument = self._require_open()
        instrument.write(f"INST:NSEL {self.config.channel}")
        raw = str(instrument.query("MEAS:CURR?")).strip()
        try:
            value = float(raw)
        except ValueError as exc:
            raise RuntimeError(
                f"Non-numeric MEAS:CURR? response from power supply: {raw!r}"
            ) from exc
        if not math.isfinite(value):
            raise RuntimeError(
                f"Non-finite MEAS:CURR? response from power supply: {value}"
            )
        return value

    def power_cycle(
        self,
        off_duration_s: float = 1.0,
        settle_s: float = 1.2,
        nominal_v: float = 12.0,
    ) -> dict[str, float]:
        if off_duration_s < 0 or settle_s < 0:
            raise ValueError("off_duration_s and settle_s must be non-negative")
        self.set_voltage(0.0)
        time.sleep(off_duration_s)
        self.set_voltage(nominal_v)
        time.sleep(settle_s)
        actual_voltage = self.read_voltage()
        assert abs(actual_voltage - nominal_v) < 1.0, (
            f"Power supply CH{self.config.channel} measured {actual_voltage:g} V "
            f"after restoring setpoint to {nominal_v:g} V"
        )
        return {
            "resource": self.config.resource_name,
            "channel": self.config.channel,
            "target_voltage_v": nominal_v,
            "measured_voltage_v": actual_voltage,
        }

    def _require_open(self) -> Any:
        if self._instrument is None:
            raise RuntimeError("PowerSupplyClient is not open")
        return self._instrument
