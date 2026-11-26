# CAN & Diagnostic Databases

Place project CAN communication matrices (`.dbc`, `.cdd`, `.ldf`) in this directory for local HIL bench execution.

## Example Matrices

Two sample `.dbc` files are included for offline unit tests and framework demonstrations:

- `example_communication_matrix.dbc`: Sample ECU and controller CAN frames (`ECU_Status`, `IO_ChannelStatus`, `IO_CommandAck`, `IO_FeatureSupport`, `IO_ConfigStatus`, `Control_Command`, `Control_FeatureConfig`, and `NM_NodeA_Heartbeat`).
- `example_ipc_matrix.dbc`: Secondary bus heartbeat frame (`NM_NodeB_Heartbeat`) demonstrating multi-DBC periodic frame scheduling.

## Using Custom Databases

`.gitignore` excludes `.dbc`, `.cdd`, `.ldf`, `.vtcfg`, `.cbf`, `.xml`, and `.xlsx` files by default (keeping only `database/example_*.dbc`).

Point the runner to custom database files using environment variables:

```powershell
$env:TEST_DBC_PATH = ".\database\custom_ecu_matrix.dbc"
$env:TEST_IPC_DBC_PATH = ".\database\custom_gateway_matrix.dbc"
```
