# Pytest HIL & ECU Test Automation Framework

[![CI - Offline & HIL Automation Pipeline](https://github.com/husainlab/pytest-canoe-hil-automation/actions/workflows/ci.yml/badge.svg)](https://github.com/husainlab/pytest-canoe-hil-automation/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Pytest](https://img.shields.io/badge/tested%20with-pytest-0A9EDC.svg)](https://docs.pytest.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

A **Hardware-in-the-Loop (HIL) and Electronic Control Unit (ECU) test automation framework** built with **Python** and **Pytest**. This reference implementation demonstrates scalable patterns for automotive `IOControl` ECU validation—combining **Vector CANoe / VT System I/O** over a TCP/CAPL bridge, direct **CAN / ISO-TP / UDS (ISO 14229)** diagnostics, **PyVISA** programmable DC power supply control, structured HTML/JSON step reporting, and GitHub Actions CI/CD.

---

## Key Capabilities & Patterns Demonstrated

- **Modular Pytest Architecture**:
  - Multi-layer `conftest.py` hierarchy with session reporting hooks, custom CLI option `--ecu-profile` (`Minimal`, `Standard`, `Extended`), and module-scoped bench lifecycle fixtures.
  - **One-time shared setup with graceful failure propagation**: Persistent ECU DID configuration executes once per module; if setup fails, the failure is recorded in a dedicated fixture report section and dependent cases skip cleanly.
  - Marker-based test segregation (`hardware`, `can`, `vt`, `diag`, `power`, `canoe`, `canoe_tcp`, `report_case`).
- **Triple-Interface HIL Control**:
  - **CANoe CAPL TCP Bridge (`test_support/tcp_client.py` + `io_control_capl/IOControl_TcpBridge.can`)**: Thread-safe, newline-delimited protocol with a dedicated reader thread that demultiplexes asynchronous 100 ms VT System I/O snapshots (`EVT|SNAPSHOT`) from synchronous `GET`/`SET` commands and readback checks.
  - **Direct CAN & UDS Stack (`test_support/diagnostics.py`)**: `python-can` + `can-isotp` + `udsoncan` + `cantools` client featuring masked multi-byte DID read-modify-write, seed-only SecurityAccess requests (`0x27`), periodic DBC heartbeat transmission, and stale-frame-safe signal polling.
  - **PyVISA SCPI Power Supply Client (`test_support/power_supply.py`)**: Automated DC supply voltage/current configuration (`INST:NSEL`, `CURR`, `VOLT`, `OUTP`, `MEAS:VOLT?`, `MEAS:CURR?`) and deterministic power cycling.
- **Forensic CAN Trace Capture (`test_support/can_trace.py`)**:
  - Hooks automatically attach a `can.ASCWriter` per test case and fixture setup, retaining `.asc` traces **only for failed executions** and linking them in the HTML report.
- **Structured Step Reporting (`test_support/reporting.py`)**:
  - `step_reporter.run_step(...)` captures expected vs. observed payloads, durations, and timestamps.
  - Supports **continue-after-failure** within a test case so cleanup and remaining assertions still execute before pytest marks the case failed during teardown, producing clickable HTML and JSON reports.
- **Safety Interlocks (`test_support/__init__.py`)**:
  - Explicit environment switches (`TEST_RUN_HW`, `TEST_ALLOW_CAN_COMMANDS`, `TEST_ALLOW_DID_WRITES`, `TEST_ALLOW_POWER_CONTROL`, `TEST_ALLOW_SYSVAR_WRITES`, `IO_ACTUATE_HARDWARE`) prevent unintended CAN transmissions, DID writes, power supply changes, or physical output actuation.
- **CI/CD & Offline Verification (`.github/workflows/ci.yml`)**:
  - 100 deterministic unit and integration tests validate socket demultiplexing (via an in-process mock TCP server), PyVISA SCPI command sequencing (via a fake VISA resource manager), virtual CAN `.asc` tracing, DBC signal encoding/decoding, UDS negative response handling, and HTML/JSON report generation on every push/PR, alongside an example self-hosted Windows HIL bench dispatch job.

---

## Architecture Overview

```mermaid
flowchart LR
    subgraph PC["HIL Workstation (Python / Pytest)"]
        Cases["io_control/tests/<br/>Parametrized Cases & Support Tests"]
        Bench["bench_tests/<br/>Health Checks & Offline Unit Tests"]
        Hooks["Root conftest.py<br/>Reporting & Trace Lifecycle Hooks"]
        Domain["test_support/io_control.py<br/>IOControl Domain Helpers"]
        TCP["test_support/tcp_client.py<br/>Async Reader + Sync Commands"]
        Diag["test_support/diagnostics.py<br/>python-can + ISO-TP + udsoncan + cantools"]
        PSU["test_support/power_supply.py<br/>PyVISA SCPI Power Supply Client"]
        Trace["test_support/can_trace.py<br/>ASC Trace Recorder"]
        Report["test_support/reporting.py<br/>HTML / JSON Reporter"]
    end

    subgraph CANoe["Vector CANoe Measurement"]
        CAPL["io_control_capl/<br/>IOControl_TcpBridge.can"]
        VTS["VT System I/O &<br/>Allow-Listed SysVars"]
        VecIF["Vector CAN Interface"]
    end

    BenchPSU["Programmable DC Power Supply<br/>(VISA: TCPIP / GPIB / USB)"]
    ECU["ECU Under Test"]

    Cases --> Domain
    Cases --> Hooks
    Bench --> TCP
    Bench --> Diag
    Bench --> PSU
    Domain --> TCP
    Domain --> Diag
    Hooks --> Report
    Hooks --> Trace
    Diag --> Trace
    TCP <-->|"TCP 127.0.0.1:50051<br/>PING / CAPS / IO / SYSVAR / EVT"| CAPL
    CAPL <--> VTS
    Diag <-->|"CAN / ISO-TP / UDS (0x7E0 / 0x7E8)"| VecIF
    PSU <-->|"SCPI / VISA"| BenchPSU
    BenchPSU -->|"12 V / 0 V Supply"| ECU
    VTS <-->|"Hardware I/O Pins"| ECU
    VecIF <-->|"CAN Bus Frames"| ECU
```

---

## Repository Structure

```text
Pytest_Automation/
├── .github/workflows/
│   └── ci.yml                           # GitHub Actions CI (offline suite + self-hosted HIL example)
├── conftest.py                          # Root pytest hooks, step_reporter fixture, CAN trace lifecycle
├── pyproject.toml                       # Pytest testpaths, markers, and Pyright configuration
├── requirements.txt                     # Python dependencies (platform-gated pywin32 for Windows COM)
├── architecture.md                      # Detailed architecture and transport design notes
├── start.md                             # Step-by-step setup and bench execution runbook
├── PROJECT_GUIDE.md                     # Developer reference guide for all modules & hooks
├── LICENSE                              # MIT License
├── database/
│   ├── README.md                        # Guide for supplying local DBC/CDD files
│   ├── example_communication_matrix.dbc # Sample ECU/controller DBC matrix for offline tests
│   └── example_ipc_matrix.dbc           # Sample secondary bus DBC for periodic NM frames
├── test_support/
│   ├── __init__.py                      # Default HIL environment variables & safety switches
│   ├── can_trace.py                     # Thread-safe CANoe-compatible ASC trace writer
│   ├── diagnostics.py                   # Vector CAN, ISO-TP, UDS (udsoncan), and cantools client
│   ├── io_control.py                    # Feature-level IOControl helpers & DID field wrappers
│   ├── power_supply.py                  # PyVISA SCPI programmable DC power supply client
│   ├── reporting.py                     # Step-by-step HTML & JSON report generator
│   ├── tcp_client.py                    # Threaded CAPL TCP bridge client
│   └── tcp_client_bidirectional.py      # Timestamped file/console logging wrapper for BridgeClient
├── io_control/
│   ├── conftest.py                      # --ecu-profile CLI option & fixture
│   └── tests/
│       ├── test_io_control_cases.py     # 10 parametrized IOControl HIL scenarios (IOC-01..IOC-10)
│       ├── test_io_control_support.py   # Offline unit tests with fakes & example DBC decoding
│       ├── test_source_inventory.py     # Test inventory integrity validation
│       └── test_vt_io.py                # VT System analog/digital I/O smoke tests
├── bench_tests/
│   ├── conftest.py                      # Hardware skip gate & live bench fixtures
│   ├── test_can_trace.py                # Virtual CAN bus ASC capture & naming tests
│   ├── test_canoe_com.py                # Optional Windows CANoe COM attachment check
│   ├── test_diagnostics.py              # Live CAN signal & UDS DID read/write smoke tests
│   ├── test_diagnostics_config.py       # Offline config, DBC decode, SecurityAccess, & DID tests
│   ├── test_power_supply.py             # Offline PyVISA SCPI tests & live PSU smoke check
│   ├── test_step_reporting.py           # HTML/JSON step reporter & deferred-failure tests
│   ├── test_tcp.py                      # Live CAPL bridge capability & sysvar smoke tests
│   ├── test_tcp_client.py               # Offline TCP client tests against an in-process server
│   └── test_vt.py                       # Live VT System I/O & allow-listed sysvar checks
└── io_control_capl/
    └── IOControl_TcpBridge.can          # CAPL TCP server node for CANoe VT System access
```

---

## Quick Start

### 1. Create a Virtual Environment & Install Dependencies

```bash
python -m venv .venv
source .venv/bin/activate        # On Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Run the Offline Verification Suite (No Hardware Required)

Disable hardware actions via the safety switches and run all 100 offline unit/integration tests:

```bash
TEST_RUN_HW=0 TEST_ALLOW_CAN_COMMANDS=0 TEST_ALLOW_DID_WRITES=0 TEST_ALLOW_POWER_CONTROL=0 \
pytest -m "not hardware and not canoe" \
       io_control/tests/test_source_inventory.py \
       io_control/tests/test_io_control_support.py \
       bench_tests/test_diagnostics_config.py \
       bench_tests/test_power_supply.py \
       bench_tests/test_tcp_client.py \
       bench_tests/test_step_reporting.py \
       bench_tests/test_can_trace.py -v
```

Expected output:

```text
======================== 100 passed in ~9s ========================
```

### 3. Run Full Collection & Hardware-Gated Dry Run

Verify all 123 tests collect cleanly and hardware-marked suites skip safely when `TEST_RUN_HW=0`:

```bash
TEST_RUN_HW=0 TEST_ALLOW_CAN_COMMANDS=0 TEST_ALLOW_DID_WRITES=0 TEST_ALLOW_POWER_CONTROL=0 \
pytest --ecu-profile Extended io_control/tests bench_tests -v
```

Expected output:

```text
======================== 100 passed, 23 skipped in ~9s ========================
```

### 4. Execute Against a Live HIL Bench (Windows + CANoe + PyVISA PSU)

See [start.md](start.md) for the complete staged bench runbook:

```powershell
# 1. Verify TCP bridge, CAN/UDS path, PyVISA PSU, and VT System I/O
python -m pytest bench_tests -v -s

# 2. Run the full IOControl test suite for a selected ECU profile
python -m pytest --ecu-profile Extended io_control\tests -v -s
```

Generated reports are saved under `IOControl/reports/` (or `$TEST_REPORT_DIR`) as timestamped `.html` and `.json` files, with `.asc` CAN traces attached for any failed test cases.

---

## CI/CD Pipeline (GitHub Actions)

[`.github/workflows/ci.yml`](.github/workflows/ci.yml) implements a two-stage automation pipeline:

1. **`offline-verification` (`ubuntu-latest`, Python 3.11 & 3.12 matrix)**:
   - Triggers automatically on every `push` and `pull_request` to `main`.
   - Verifies Python compilation (`py_compile`), full test collection (`123 tests`), all 100 offline unit/integration tests, and the full hardware-gated dry run (`100 passed, 23 skipped`), uploading JUnit XML and HTML/JSON report artifacts.
2. **`hil-bench-execution` (`workflow_dispatch`, self-hosted Windows HIL runner)**:
   - Demonstrates how to gate physical bench execution behind manual dispatch (`run_hil_bench: true` + `ecu_profile` selector).
   - Runs staged `bench_tests` readiness checks (`test_tcp.py`, `test_diagnostics.py`, `test_power_supply.py`, `test_vt.py`) before executing `io_control/tests` and archiving retained `.asc` CAN traces and HTML/JSON reports.

---

## Safety Switches

| Variable | Default | Purpose |
|---|---|---|
| `TEST_RUN_HW` | `1` | Master gate for hardware bench fixtures (`0` skips all live HIL tests). |
| `TEST_ALLOW_CAN_COMMANDS` | `1` | Authorizes CAN frame transmission (`send_can_signal_values`, periodic NM frames). |
| `TEST_ALLOW_DID_WRITES` | `1` | Authorizes UDS `WriteDataByIdentifier` (`0x2E`) persistent ECU writes. |
| `TEST_ALLOW_POWER_CONTROL` | `1` | Authorizes PyVISA SCPI voltage/output commands on the bench power supply. |
| `TEST_ALLOW_SYSVAR_WRITES` | unset | Opt-in gate for System Variable write smoke tests in `bench_tests/test_vt.py`. |
| `IO_ACTUATE_HARDWARE` | unset | Opt-in gate (paired with `IO_EXPECTED_ACTION` & `IO_START_OPPOSITE`) before physically pulsing actuator hardware. |
| `TEST_CANOE_COM` | unset | Opt-in gate for Windows COM verification of the open CANoe `.cfg`. |

---

## Technologies & Skills Demonstrated

- **Test Automation & Software Engineering**: Python 3.10+, Pytest (hooks, fixtures, parametrization, custom markers), monkeypatching/fakes, type hints, thread synchronization (`threading.Lock`, `threading.Condition`, `threading.Event`), socket programming (`socket`, `socketserver`).
- **Automotive & Instrumentation Protocols**: `python-can`, `can-isotp` (ISO 15765-2), `udsoncan` (ISO 14229 UDS services `0x10`, `0x11`, `0x22`, `0x27`, `0x2E`, `0x3E`), `cantools` (DBC encoding/decoding), `pyvisa` (SCPI instrument control), CAN / CAN FD, Vector CANoe, CAPL, Vector VT System.
- **HIL & CI/CD Practices**: GitHub Actions (cloud offline CI matrix + self-hosted Windows HIL bench dispatch), safety interlocks, forensic CAN `.asc` trace retention on failure, structured HTML/JSON/JUnit reporting.

---

## License

This project is licensed under the MIT License — see the [LICENSE](LICENSE) file for details.
