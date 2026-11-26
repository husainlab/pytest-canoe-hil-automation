# Start: Running the Tests

This guide lists prerequisites, safety switches, CI/CD automation, and the recommended order for running offline unit tests and live HIL bench checks. For code architecture details, see [architecture.md](architecture.md) and [PROJECT_GUIDE.md](PROJECT_GUIDE.md).

## 1. Prerequisites

| Prerequisite | Why it is needed |
| --- | --- |
| Python 3.10 or newer (3.12+ recommended) | The codebase uses `X \| Y` union type hints and modern `pytest` features. |
| Local virtual environment (`.venv`) | Isolates `pytest`, `python-can`, `can-isotp`, `udsoncan`, `cantools`, and `pyvisa`. |
| **For live bench runs only:** Windows PC with Vector hardware & CANoe | Required for direct Vector CAN/UDS communication and the CAPL TCP bridge. |
| **For live bench runs only:** VISA-compatible DC power supply & driver | Required for PyVISA SCPI voltage control and power-cycle sequences (`TEST_VISA_RESOURCE`). |
| **For live bench runs only:** CANoe measurement running with `io_control_capl/IOControl_TcpBridge.can` | Listens on `127.0.0.1:50051` while the CANoe measurement is active. |
| **For live bench runs only:** Bench operator supervision | Feature tests can actuate physical hardware, cycle power, and write ECU DIDs. |

### 1.1 Create the Python Environment

**macOS / Linux (offline tests & development):**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

**Windows PowerShell (bench execution):**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

### 1.2 Verify Test Collection

```bash
python -m pytest --collect-only -q
```

Expected result: `123 tests collected`.

## 2. Safety Switches for Offline vs. Bench Runs

Four core switches in `test_support/__init__.py` default to `1` so a bench operator can run tests immediately on an authorized rig. Always set them to `0` when running offline or on a workstation without hardware:

**macOS / Linux:**

```bash
export TEST_RUN_HW=0
export TEST_ALLOW_CAN_COMMANDS=0
export TEST_ALLOW_DID_WRITES=0
export TEST_ALLOW_POWER_CONTROL=0
```

**Windows PowerShell:**

```powershell
$env:TEST_RUN_HW = "0"
$env:TEST_ALLOW_CAN_COMMANDS = "0"
$env:TEST_ALLOW_DID_WRITES = "0"
$env:TEST_ALLOW_POWER_CONTROL = "0"
```

## 3. Recommended Execution Order

| Step | Target | Needs HIL Bench? | Purpose |
| --- | --- | --- | --- |
| A | Offline suite (Section 3.1) | No | Validates protocol parsing, PyVISA SCPI mocks, DBC decoding, reporting, and CAN tracing. |
| B | `bench_tests/test_tcp.py` | Yes (CANoe bridge) | Confirms CAPL TCP bridge reachability and capabilities. |
| C | `bench_tests/test_diagnostics.py` | Yes (CAN & ECU) | Confirms Vector CAN signal reading and UDS DID access. |
| D | `bench_tests/test_power_supply.py` | Yes (PyVISA PSU) | Confirms VISA power supply `*IDN?` and `MEAS:VOLT?` communication. |
| E | `bench_tests/test_vt.py` | Yes (CANoe bridge) | Confirms VT System I/O discovery and allow-listed SysVar reads. |
| F | `bench_tests/test_canoe_com.py` | Yes (Windows COM) | Optional check verifying the expected CANoe `.cfg` is open. |
| G | `io_control/tests/test_vt_io.py` | Yes (CANoe bridge) | Checks `IOControl` VT inputs/outputs before full feature run. |
| H | `io_control/tests` | Yes (Full bench) | Runs all 10 parametrized feature cases plus offline support checks. |

### 3.1 Step A: Run Offline Tests (No Hardware)

```bash
TEST_RUN_HW=0 TEST_ALLOW_CAN_COMMANDS=0 TEST_ALLOW_DID_WRITES=0 TEST_ALLOW_POWER_CONTROL=0 \
python -m pytest \
  -m "not hardware and not canoe" \
  io_control/tests/test_source_inventory.py \
  io_control/tests/test_io_control_support.py \
  bench_tests/test_diagnostics_config.py \
  bench_tests/test_power_supply.py \
  bench_tests/test_tcp_client.py \
  bench_tests/test_step_reporting.py \
  bench_tests/test_can_trace.py -v
```

Expected output: `100 passed`. Do not proceed to live bench runs if any offline test fails.

To run the entire discovered suite in dry-run mode (running offline tests and skipping hardware-gated tests):

```bash
TEST_RUN_HW=0 TEST_ALLOW_CAN_COMMANDS=0 TEST_ALLOW_DID_WRITES=0 TEST_ALLOW_POWER_CONTROL=0 \
python -m pytest --ecu-profile Extended io_control/tests bench_tests -v
```

Expected output: `100 passed, 23 skipped`.

## 4. Live HIL Bench Steps (B to F)

Ensure `TEST_RUN_HW`, `TEST_ALLOW_CAN_COMMANDS`, `TEST_ALLOW_DID_WRITES`, and `TEST_ALLOW_POWER_CONTROL` are `1`, `TEST_DBC_PATH` / `TEST_IPC_DBC_PATH` point to your bench DBC matrices, `TEST_VISA_RESOURCE` points to your bench power supply, and the CANoe measurement is running.

### 4.1 Step B: TCP Bridge Check

```powershell
python -m pytest bench_tests\test_tcp.py -v -s
```

If this fails with `BridgeUnavailable` or a `PING` timeout, verify the CAPL node is compiled and the CANoe measurement is started before proceeding.

### 4.2 Step C: CAN & UDS Check

```powershell
python -m pytest bench_tests\test_diagnostics.py -v -s
```

### 4.3 Step D: PyVISA Power Supply Check

```powershell
$env:TEST_VISA_RESOURCE = "TCPIP0::192.168.1.50::inst0::INSTR"
python -m pytest bench_tests\test_power_supply.py -v -s
```

### 4.4 Step E: VT System I/O Check

```powershell
python -m pytest bench_tests\test_vt.py -v -s
```

To also exercise allow-listed System Variable writes:

```powershell
$env:TEST_ALLOW_SYSVAR_WRITES = "1"
python -m pytest bench_tests\test_vt.py -k system_variable_writes -v -s
```

### 4.5 Step F: CANoe COM Check (Optional, Windows Only)

```powershell
$env:TEST_CANOE_COM = "1"
$env:TEST_CANOE_CONFIG = "C:\HIL\CANoe\VehicleBench.cfg"
python -m pytest bench_tests\test_canoe_com.py -v -s
```

## 5. Feature Module Steps (G and H)

### 5.1 Step G: Module VT I/O Readiness

```powershell
python -m pytest io_control\tests\test_vt_io.py -v -s
```

Hardware actuator pulsing in `test_vt_io.py` requires explicit physical-safety confirmation:

```powershell
$env:IO_ACTUATE_HARDWARE = "1"
$env:IO_EXPECTED_ACTION = "activate"   # or "deactivate"
$env:IO_START_OPPOSITE = "1"
```

### 5.2 Step H: Full `IOControl` Suite

```powershell
python -m pytest --ecu-profile Extended io_control\tests -v -s
```

- `--ecu-profile` is required for `io_control/tests` and accepts: `Minimal`, `Standard`, `Extended`.
- On `Minimal`, actuation scenarios are skipped automatically because the minimal hardware profile does not support motorized actuation.

Reports are written to `IOControl/reports/` (or `$TEST_REPORT_DIR/IOControl/reports/`) as `test_report_<timestamp>.html` and `.json`, with failed CAN `.asc` traces saved in `can_traces/`.

## 6. Automated CI/CD Execution

The repository includes a GitHub Actions workflow in [`.github/workflows/ci.yml`](.github/workflows/ci.yml):

- **On `push` / `pull_request` to `main`**: Runs `offline-verification` on `ubuntu-latest` (Python 3.11 and 3.12), executing syntax checks, test collection, all 100 offline tests, and a hardware-gated dry run, then uploads JUnit XML and HTML/JSON report artifacts.
- **Manual `workflow_dispatch` with `run_hil_bench: true`**: Triggers the example `hil-bench-execution` job targeting a self-hosted `[self-hosted, Windows, hil-bench]` runner to execute `bench_tests` readiness checks followed by `io_control/tests` for the chosen `--ecu-profile`.
