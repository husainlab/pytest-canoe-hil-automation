# Pytest Automation Project Guide

This guide walks through every module, hook, fixture, safety switch, CI/CD workflow, and communication transport in the repository so engineers new to Python, `pytest`, or automotive HIL automation can understand and extend the framework.

---

## 1. Safety First: Hardware & Write Interlocks

Bench tests can transmit CAN messages, adjust DC supply voltages via PyVISA, pulse VT System hardware outputs, and persist UDS Data Identifiers (DIDs) into ECU non-volatile memory. Environment switches gate every state-changing action:

| Environment Variable | Default (`test_support/__init__.py`) | Controls | Where Checked |
|---|---|---|---|
| `TEST_RUN_HW` | `"1"` | Allows connecting to Vector CAN hardware, PyVISA PSU, and the CANoe CAPL bridge. Set to `"0"` for offline runs. | `bench_tests/conftest.py`, `io_control/tests/test_vt_io.py`, `io_control/tests/test_io_control_cases.py` |
| `TEST_ALLOW_CAN_COMMANDS` | `"1"` | Authorizes CAN frame transmission and periodic NM schedules. | `test_support/diagnostics.py`, `io_control/tests/test_io_control_cases.py` |
| `TEST_ALLOW_DID_WRITES` | `"1"` | Authorizes UDS `WriteDataByIdentifier` (`0x2E`) requests. | `test_support/diagnostics.py`, `bench_tests/test_diagnostics.py`, `io_control/tests/test_io_control_cases.py` |
| `TEST_ALLOW_POWER_CONTROL` | `"1"` | Authorizes PyVISA SCPI power supply voltage/output commands. | `test_support/power_supply.py`, `io_control/tests/test_io_control_cases.py`, `bench_tests/test_power_supply.py` |
| `TEST_ALLOW_SYSVAR_WRITES` | unset | Opt-in gate for System Variable write smoke test. | `bench_tests/test_vt.py` |
| `IO_ACTUATE_HARDWARE` | unset | Opt-in gate for physical control switch pulsing (requires `IO_EXPECTED_ACTION` and `IO_START_OPPOSITE=1`). | `io_control/tests/test_vt_io.py` |
| `TEST_CANOE_COM` | unset | Opt-in gate for attaching to CANoe via Windows COM. | `bench_tests/test_canoe_com.py` |

When any submodule of `test_support` is imported (which happens automatically in root `conftest.py`), `test_support/__init__.py` populates defaults via `os.environ.setdefault(...)`, so caller-defined values always take precedence.

---

## 2. Configuration & Environment Variables

### 2.1 `pyproject.toml`

- `testpaths = ["io_control/tests", "bench_tests"]`: Limits default pytest discovery to the feature suite and bench checks.
- `addopts = "-ra"`: Prints a short summary of skipped, failed, and xfailed tests at the end of every session.
- `pythonpath = ["."]`: Ensures `import test_support` resolves from the repository root without editable installs.
- `markers`: Registers `hardware`, `can`, `vt`, `diag`, `power`, `canoe`, `canoe_tcp`, and `report_case`.

### 2.2 Complete Environment Variable Reference

| Variable | Package / Code Default | Purpose |
|---|---|---|
| `TEST_VECTOR_APP` | `"CANoe"` (package) / `"python-can"` (code) | Vector hardware application mapping name. |
| `TEST_CAN_CHANNEL` | `"0"` | Vector CAN channel index (`int`). |
| `TEST_CAN_TX_ID` | `"0x7E0"` | 11-bit UDS physical request CAN ID. |
| `TEST_CAN_RX_ID` | `"0x7E8"` | 11-bit UDS physical response CAN ID. |
| `TEST_UDS_TIMEOUT_S` | `"2.0"` | Overall UDS request timeout in seconds. |
| `TEST_DBC_PATH` | `./database/example_communication_matrix.dbc` | Primary CAN communication matrix loaded by `cantools`. |
| `TEST_IPC_DBC_PATH` | `./database/example_ipc_matrix.dbc` | Secondary bus DBC used for periodic NM heartbeat frames. |
| `TEST_TCP_HOST` | `"127.0.0.1"` | Host address for the CANoe CAPL TCP bridge. |
| `TEST_TCP_PORT` | `"50051"` | TCP port matching `HIL_TCP_PORT` in `IOControl_TcpBridge.can`. |
| `TEST_TCP_TIMEOUT_S` | `"2.0"` | Socket connect and command response timeout in seconds. |
| `TEST_VISA_RESOURCE` | `"TCPIP0::192.168.1.50::inst0::INSTR"` | VISA resource string for the programmable DC power supply. |
| `TEST_VISA_LIBRARY` | `""` | Optional PyVISA backend path (e.g., `"@py"` for pyvisa-py or vendor VISA DLL). |
| `TEST_VISA_TIMEOUT_MS` | `"2000"` | VISA query/write timeout in milliseconds. |
| `TEST_PSU_CHANNEL` | `"1"` | Power supply output channel index (`INST:NSEL`). |
| `TEST_PSU_MAX_VOLTAGE_V` | `"16.0"` | Upper safety limit for `PowerSupplyClient.set_voltage()`. |
| `TEST_PSU_CURRENT_LIMIT_A` | `"5.0"` | Default DC current limit (`CURR`) programmed on output enable. |
| `TEST_REPORT_DIR` | Pytest rootpath | Base output folder for `<module>/reports/`. |
| `TEST_CANOE_CONFIG` | `C:\HIL\CANoe\VehicleBench.cfg` | Expected `.cfg` path checked by `bench_tests/test_canoe_com.py`. |

---

## 3. Pytest Execution Lifecycle (`conftest.py` & `io_control/conftest.py`)

1. **CLI Option Registration**: `io_control/conftest.py` defines `--ecu-profile` (`Minimal`, `Standard`, `Extended`) and exposes the `ecu_profile` fixture.
2. **Session Configuration (`pytest_configure`)**: Root `conftest.py` initializes `SessionStepReporter` (anchoring a single session timestamp used across JSON, HTML, and `.asc` filenames) and registers CAN trace helper hooks.
3. **Per-Test Setup (`pytest_runtest_setup`)**: If an active `DiagnosticClient` is open on the pytest config, `_begin_case_trace` attaches a `CanTrace` listener before the test body executes.
4. **Step Reporting (`step_reporter` fixture)**: Reads `@pytest.mark.report_case(module=..., testcase_id=..., title=...)`, binds a `CaseStepReporter`, yields it to the test, and calls `reporter.raise_if_failed()` on teardown so all deferred step failures surface cleanly.
5. **Outcome & Trace Finalization (`pytest_runtest_makereport`)**: On teardown, keeps the `.asc` trace file only if the test failed (`trace.finish(keep=failed)`) and records the outcome/error into `SessionStepReporter`.
6. **Session Teardown (`pytest_sessionfinish`)**: Promotes exit code to `TESTS_FAILED` if shared fixture preparation failed, writes `<module>/reports/test_report_<ts>.html` and `.json`, and cleans transient `__pycache__` / `.pytest_cache` directories.

---

## 4. `test_support/` Infrastructure

### 4.1 `tcp_client.py` & `tcp_client_bidirectional.py`

`BridgeClient` communicates with `IOControl_TcpBridge.can` over a persistent TCP socket using ASCII newline-delimited frames:

- **Asynchronous Reader Thread (`_reader_loop`)**: Continuously reads `EVT|SNAPSHOT|...` (100 ms sample stream) and `EVT|ERROR|...` events while routing synchronous `OK|...` / `ERR|...` replies to `_pending_event`.
- **Protocol Methods**:
  - `ping()` / `get_capabilities()`
  - `read_io_value(channel, property_name)` (`Avg` or `DigitalOutput`)
  - `set_digital_output(channel, 0 | 1)` (with readback verification)
  - `read_system_variable(namespace, name)` / `set_system_variable(namespace, name, int)`
  - `read_io_snapshot()` / `monitor_io(callback, stop_event, interval_s)`
- `tcp_client_bidirectional.py` subclasses `BridgeClient` to log every command, reply, and snapshot to both stdout and a timestamped file under `bench_tests/logs/`.

### 4.2 `diagnostics.py`

`DiagnosticClient` wraps `python-can`, `can-isotp`, `udsoncan`, and `cantools`:

- **`RawDidCodec`**: Passes raw `bytes` payloads for arbitrary DIDs without pre-registering every codec in `udsoncan`.
- **Local P2 Timing (`_make_uds_client_config`)**: Uses `p2_timeout = 1.0` and `use_server_timing = False` to avoid flaky ECU timing advertisement overrides on HIL rigs.
- **Masked Bit-Field Writes (`write_did_fields`)**: Reads the current DID length/value, applies `(current & ~mask) | value` per byte index, writes back via `0x2E`, and confirms exact readback.
- **Seed-Only SecurityAccess (`request_security_seed`)**: Sends `0x27 <level>` and returns only `seed_provided`, `seed_length`, or NRC metadata without exposing raw seed bytes.
- **Subscribed CAN Monitoring (`_RelevantCanFrames`)**: Buffers up to 256 frames per subscribed message ID, detects queue overflows, clears stale buffered frames via `clear_pending_frames()`, waits for decoded DBC choice values via `wait_for_signal()`, and samples time windows via `collect_signal_values()`.
- **Periodic CAN Tasks (`start_periodic_can_messages`)**: Uses DBC `GenMsgCycleTime` and `GenSigStartValue` attributes, cleaning up all active tasks safely via `ExitStack` even if one task fails to start.

### 4.3 `power_supply.py`

`PowerSupplyClient` controls a bench DC power supply over PyVISA using SCPI commands:

- Validates `TEST_ALLOW_POWER_CONTROL=1`, voltage range (`0..voltage_limit_v`), and finite current limits.
- Supports `identify()` (`*IDN?`), `set_voltage()`, `read_voltage()` (`MEAS:VOLT?`), `read_current()` (`MEAS:CURR?`), and `power_cycle()` (0 V off-window followed by 12 V restoration and readback assertion).
- Accepts an optional `resource_manager` injection so unit tests can exercise all SCPI command sequences offline.

### 4.4 `can_trace.py`

`CanTrace` wraps `can.ASCWriter` behind a `threading.Lock` and registers as a `python-can` `Notifier` listener. `finish(keep=False)` removes the listener, stops the writer, surfaces any background notifier exception, and deletes the file when `keep` is `False`.

### 4.5 `io_control.py`

Encapsulates `IOControl`-specific signal names, DIDs, and output verification timing:

- `verify_actuation(...)`: Validates output drive voltage (`>= 9 V`), sustained actuation duration, turn-off settle (`<= 2 V`), and resulting CAN status/ack signals (`IO_ChannelStatus.ChannelState`, `IO_CommandAck.AckStatus`).
- `write_verified_did_value(...)`, `write_verified_did_fields(...)`, `read_verified_did_fields(...)`: Reusable verified DID helpers with bit-overlap validation.
- `send_io_command(...)` / `send_auto_mode_off(...)`: Sends `Control_Command.CommandType` and `Control_FeatureConfig.AutoModeRequest` CAN frames after clearing stale response frames.

### 4.6 `reporting.py`

`SessionStepReporter` and `CaseStepReporter` record structured per-step results and generate self-contained HTML reports (with a clickable test-case index table, color-coded `PASSED`/`FAILED`/`SKIPPED` cells, and relative `can_traces/*.asc` links) alongside JSON output.

---

## 5. CAPL Bridge Node (`io_control_capl/IOControl_TcpBridge.can`)

Designed to run inside Vector CANoe on port `50051`:

- Discovers available `VTS::<channel>::Avg` and `VTS::<channel>::DigitalOutput` system variables across a 16-channel HIL allow-list (`DO_ChannelA`, `DO_ChannelB`, `DI_ControlSwitch`, `DI_ServicePin`, `DI_Start`, `DI_Ignition`, `DI_WakeInput`, `DI_InterlockA`, `DO_StatusLed`, etc.) on `on start`.
- Samples and pushes `EVT|SNAPSHOT|seq=<n>;...` every 100 ms using a CAPL `msTimer`.
- Enforces an explicit System Variable allow-list (4 read-only status variables, 3 bounded writable control variables) and rejects concurrent second TCP connections.

---

## 6. Feature Test Suite (`io_control/tests/`)

- **`test_io_control_cases.py`**: Defines 10 parametrized `IOControlCase` entries (`IOC-01`–`IOC-10`) covering feature configuration (`0xF307`), positive actuation (`IgnitionOn`, `Running`), negative state gating (`Standby`, `Cranking`, `ServiceMode`), duplicate-command suppression (`already`), channel fault handling (`fault`), and mode-transition recovery (`mode_transition`).
- **`test_io_control_support.py`**: Offline unit tests verifying DID encoding/readback, stale-frame clearing, output-idle gating before pulsing, periodic DBC task cleanup, PyVISA power-cycle delegation, fixture failure propagation, and DBC signal encoding against `database/example_communication_matrix.dbc`.
- **`test_source_inventory.py`**: Ensures the 10-case inventory remains non-empty and has unique `IOC-*` identifiers.
- **`test_vt_io.py`**: Live VT System measurements and opt-in physical control-switch pulse test.

---

## 7. CI/CD Pipeline (`.github/workflows/ci.yml`)

- **`offline-verification`**: Runs automatically on `push` / `pull_request` to `main` across Python 3.11 and 3.12 on `ubuntu-latest`. Validates `py_compile`, test collection, all 100 offline unit/integration tests, and the full `TEST_RUN_HW=0` dry run, archiving JUnit XML and HTML/JSON reports.
- **`hil-bench-execution`**: Example `workflow_dispatch` job targeting `[self-hosted, Windows, hil-bench]`, demonstrating staged bench smoke checks (`bench_tests`) followed by `io_control/tests` for the selected `--ecu-profile`.

---

## 8. Adding a New ECU Feature Module

1. Create `<module_name>/conftest.py` (if module-specific CLI options/fixtures are needed) and `<module_name>/tests/test_<module_name>_cases.py`.
2. Add `<module_name>/tests` to `testpaths` in `pyproject.toml`.
3. Add domain helpers under `test_support/<module_name>.py` while keeping transport/reporting code module-neutral.
4. Decorate tests with `@pytest.mark.report_case(module="<module_name>", testcase_id=..., title=...)` and request `step_reporter` to automatically emit `<module_name>/reports/test_report_<timestamp>.html` and `.json`.
5. Add offline unit tests using fakes, virtual CAN buses, and example DBC files under `database/` so CI validates changes without bench hardware.
