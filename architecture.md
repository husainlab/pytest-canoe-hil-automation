# Pytest HIL Automation Architecture

## 1. Purpose and Scope

This repository implements a Python/Pytest execution framework for
Hardware-in-the-Loop (HIL) and Electronic Control Unit (ECU) validation.
The reference feature module `IOControl` defines 10 parametrized test cases
(`IOC-01` through `IOC-10`) built around a shared ECU setup fixture. Shared
transports, PyVISA power supply control, CAN trace capture, diagnostic tooling,
reporting infrastructure, bench health checks, offline unit tests, and CI/CD
automation are cleanly separated so additional ECU modules can reuse the same
foundation.

For a file-by-file walkthrough, see [PROJECT_GUIDE.md](PROJECT_GUIDE.md).

## 2. System Component Map

```text
┌─────────────────────────── HIL Workstation ───────────────────────────┐
│ Python / pytest                                                       │
│  ├─ io_control/tests/test_io_control_cases.py                         │
│  ├─ test_support/io_control.py      ─ IOControl DID/CAN semantics     │
│  ├─ bench_tests/                    ─ readiness checks & unit tests   │
│  └─ test_support/                                                     │
│      ├─ tcp_client.py    ──── TCP 127.0.0.1:50051 ──────┐             │
│      ├─ diagnostics.py   ──── python-can / ISO-TP / UDS ┼─┐           │
│      └─ power_supply.py  ──── PyVISA / SCPI ────────────┼─┼──┐        │
│                                                         │ │  │        │
│ Vector CANoe Measurement                                │ │  │        │
│  ├─ CAPL node: io_control_capl/IOControl_TcpBridge.can ◄┘ │  │        │
│  ├─ VT System I/O and allow-listed System Variables       │  │        │
│  └─ Vector CAN Interface ◄────────────────────────────────┘  │        │
└──────────────────────────────────┬───────────────────────────┼────────┘
                                   │ CAN / CAN FD Network      │ SCPI
                                   ▼                           ▼
                            ECU Under Test ◄──── 12 V / 0 V ──── Programmable DC PSU
```

The typical bench arrangement runs Python/pytest alongside a Vector CANoe
measurement and a VISA-accessible DC power supply:

- `TEST_TCP_HOST` defaults to `127.0.0.1` and `TEST_TCP_PORT` defaults to
  `50051`.
- Direct CAN frame monitoring and UDS diagnostics use `python-can` over the
  local Vector interface (`TEST_VECTOR_APP` and `TEST_CAN_CHANNEL`).
- Bench power supply control uses `PyVISA` (`TEST_VISA_RESOURCE`,
  `TEST_PSU_CHANNEL`, `TEST_PSU_CURRENT_LIMIT_A`).

`test_support/__init__.py` populates default bench environment variables using
`os.environ.setdefault` when `test_support` is imported, preserving any
explicit overrides set by the caller. Profile selection is handled via the
`--ecu-profile` CLI option defined in
[io_control/conftest.py](io_control/conftest.py).

## 3. Repository Layout and Responsibilities

```text
Pytest_Automation/
├─ .github/workflows/ci.yml
├─ README.md
├─ LICENSE
├─ start.md
├─ architecture.md
├─ PROJECT_GUIDE.md
├─ pyproject.toml
├─ requirements.txt
├─ conftest.py
├─ database/
│  ├─ README.md
│  ├─ example_communication_matrix.dbc
│  └─ example_ipc_matrix.dbc
├─ test_support/
│  ├─ __init__.py
│  ├─ can_trace.py
│  ├─ diagnostics.py
│  ├─ io_control.py
│  ├─ power_supply.py
│  ├─ reporting.py
│  ├─ tcp_client.py
│  └─ tcp_client_bidirectional.py
├─ io_control/
│  ├─ conftest.py
│  └─ tests/
│     ├─ test_io_control_cases.py
│     ├─ test_io_control_support.py
│     ├─ test_source_inventory.py
│     └─ test_vt_io.py
├─ bench_tests/
│  ├─ __init__.py
│  ├─ conftest.py
│  ├─ test_can_trace.py
│  ├─ test_canoe_com.py
│  ├─ test_diagnostics.py
│  ├─ test_diagnostics_config.py
│  ├─ test_power_supply.py
│  ├─ test_step_reporting.py
│  ├─ test_tcp.py
│  ├─ test_tcp_client.py
│  └─ test_vt.py
└─ io_control_capl/
   └─ IOControl_TcpBridge.can
```

- **`.github/workflows/ci.yml`**: GitHub Actions workflow running offline unit
  tests across Python 3.11 and 3.12 on every push/PR plus an optional
  self-hosted Windows HIL bench dispatch job.
- **`test_support/`**: Module-neutral TCP/VT client, Vector CAN/UDS transport,
  PyVISA SCPI power supply client, CAN ASC trace capture, structured HTML/JSON
  reporting, and `IOControl` domain helpers.
- **`io_control/`**: Feature-specific fixtures, ECU profile CLI option,
  parametrized acceptance cases, VT I/O smoke test, inventory check, and
  offline unit tests.
- **`bench_tests/`**: Bench-readiness smoke checks (TCP bridge, CAN/UDS, PyVISA
  PSU, VT System, CANoe COM) and deterministic offline tests using mock socket
  servers, fake VISA resources, virtual CAN buses, and fake UDS clients.
- **`io_control_capl/`**: Minimal CAPL TCP bridge source loaded inside CANoe.
- **`database/`**: Example `.dbc` communication matrices for offline tests and
  instructions for supplying local `.dbc`/`.cdd` files.
- **Root `conftest.py`**: Shared pytest hooks for CAN trace lifecycle,
  `step_reporter` fixture binding, cache cleanup, and report generation.

## 4. Three Bench Communication Interfaces

### 4.1 TCP Path: Python to CAPL to CANoe VT System

`test_support.tcp_client.BridgeClient` connects to the CAPL node on
`TEST_TCP_HOST:TEST_TCP_PORT` (default `127.0.0.1:50051`). The CAPL node runs
inside CANoe and implements a newline-delimited ASCII request/response protocol
combined with asynchronous pushed events:

- `PING` and `CAPS` for reachability and protocol/capability discovery.
- Asynchronous `EVT|SNAPSHOT|...` events sampled every 100 ms.
- `GET|IO` and `SET|IO` for discovered `Avg` and `DigitalOutput` VT channels.
- `GET|SYSVAR` and `SET|SYSVAR` for an explicit System Variable allow-list.
- A dedicated reader thread (`canoe-tcp-bridge-reader`) that demultiplexes
  pushed snapshot/error events from synchronous command responses on one socket.

Every CAPL write performs an immediate readback verification before returning
`OK|INT|...`. Arbitrary CAN frame injection or unlisted System Variable writes
are rejected at the protocol boundary.

### 4.2 Vector CAN Path: Python to ECU (UDS + Decoded Signals)

`test_support.diagnostics.DiagnosticClient` opens a Vector CAN channel via
`python-can`, layers ISO-TP (`can-isotp`) on 11-bit normal addressing (default
request `0x7E0`, response `0x7E8`), and executes UDS requests with `udsoncan`.
Key patterns include:

- **Explicit local P2 timing**: Configures `p2_timeout = 1.0` and
  `use_server_timing = False` under an overall `request_timeout`.
- **Masked DID read-modify-write**: `write_did_fields()` reads the existing
  multi-byte DID, updates only specified byte masks, writes the updated payload,
  and verifies the DID readback.
- **Seed-only SecurityAccess helper**: `request_security_seed()` exercises
  UDS service `0x27` without embedding security key algorithms or exposing raw
  seed bytes in logs/results.
- **DBC-driven signal monitoring**: Uses `cantools` and a `python-can`
  `Notifier` listener (`_RelevantCanFrames`) to buffer only subscribed frames,
  discard stale frames before assertions, wait for expected choice values, and
  collect observation windows for negative tests.
- **CAN trace capture**: `CanTrace` attaches a `can.ASCWriter` to the notifier
  and retains `.asc` files only when a test case or fixture setup fails.

### 4.3 PyVISA Path: Python to Programmable DC Power Supply

`test_support.power_supply.PowerSupplyClient` controls the bench DC power supply
over VISA (LAN/TCPIP, GPIB, or USB) using standard SCPI commands:

- Selects the configured channel (`INST:NSEL`), enforces voltage and current
  bounds, toggles output state (`OUTP ON` / `OUTP OFF`), and reads back
  measured voltage (`MEAS:VOLT?`) and current (`MEAS:CURR?`).
- Provides `power_cycle()` for deterministic cold resets during ECU service-mode
  configuration, gated by `TEST_ALLOW_POWER_CONTROL=1`.

## 5. `IOControl` Execution Flow

1. **Bench initialization (`io_bench`)**: Checks `TEST_RUN_HW`,
   `TEST_ALLOW_CAN_COMMANDS`, `TEST_ALLOW_DID_WRITES`, and
   `TEST_ALLOW_POWER_CONTROL`, verifies `TEST_DBC_PATH`, pings the CAPL bridge,
   opens `PowerSupplyClient`, and opens `DiagnosticClient` once per module.
2. **One-time module setup (`io_fixture_setup`)**: Starts periodic
   network-management frames (`0x300` and `0x301`), sets the PyVISA power supply
   to 12 V, reads ECU identification DIDs (`0xF195`, `0xF194`), enters
   `IgnitionOn` state, runs diagnostic DID configuration, hard-resets the ECU,
   and verifies DID readbacks. If setup fails, the failure is cached and
   subsequent dependent cases skip cleanly.
3. **Profile-aware state control**: Supports pin-driven transitions for
   `Minimal`/`Standard` profiles and UDS operating-state control (`0xF200`) for
   `Extended`, transitioning through `Standby` before `IgnitionOn` or `Running`.
4. **Test execution & deferred assertions**: Each `step_reporter.run_step(...)`
   records expected vs. observed output and duration. By default, cases continue
   through remaining steps and cleanup after a step failure, then fail in
   teardown with a consolidated summary of all failed steps.
5. **Session reporting**: At `pytest_sessionfinish`, root hooks write
   timestamped HTML and JSON reports to `IOControl/reports/` (or `$TEST_REPORT_DIR`)
   and link retained `.asc` CAN traces for failed cases.

## 6. Safety Gates and Operational Limits

- **Multi-layered opt-in flags**: `TEST_RUN_HW`, `TEST_ALLOW_CAN_COMMANDS`,
  `TEST_ALLOW_DID_WRITES`, `TEST_ALLOW_POWER_CONTROL`,
  `TEST_ALLOW_SYSVAR_WRITES`, `TEST_CANOE_COM`, and `IO_ACTUATE_HARDWARE` gate
  hardware and state-changing actions.
- **Single-client unauthenticated TCP bridge**: The CAPL server binds
  `0.0.0.0:50051` without authentication and accepts one active client. Run only
  on an isolated HIL bench network with host firewall protections.
- **Seed-only SecurityAccess**: `DiagnosticClient` requests seeds without
  implementing secret key calculation algorithms.
