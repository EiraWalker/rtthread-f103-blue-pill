# Renode: periodic air telemetry and DX32 shell

> Historical gate for `58a6530` and earlier raw-shell firmware. For the
> authenticated firmware, use `tests/ble-auth/run.py`; see `BLE-AUTH.md`.

Run the exact uninstrumented BLE-enabled Standard RT-Thread ELF with Renode 1.17.1. Supply the ELF's SHA-256 and a new evidence directory:

```sh
python -B tests/renode-ble/run.py --renode RENODE_EXE --elf CANDIDATE_ELF --expect-sha256 SHA256 --out NEW_DIR
```

The default `portable-64k` profile models 64 KiB Flash and 20 KiB SRAM. Use `--profile candidate-128k` for a 128 KiB build; it keeps the 20 KiB SRAM bound. Neither profile verifies physical Flash capacity. Add `--telemetry-only` to skip the DX32 shell lease tests while exercising the periodic service, on-demand commands, and watch.

The gate observes real SC8 USART2 and AHT20 GPIO/I²C transactions and raw USART1/3 output. It checks:

- No sample before the first deadline; one sample near 5 seconds and no telemetry by default. `air` and `air sensor` still sample on demand; `air send` returns unknown/usage.
- Enabling does not replay a cached sample. Asynchronous v2 records at the next fixed deadlines include a successful sample, a subsequent bad-AHT20-CRC sample with `null` temperature/RH and valid `522` ppm, then recovery with a negative temperature. Sequence numbers count muted and failed periodic samples; `elapsed_ms` reflects sample completion, not the trigger or a shell command. Each record ends in LF; after a partial shell prompt or echo, a separate LF starts the record on its own line.
- Disabling suppresses UART3 records without stopping sampling. `air watch` initially renders the cached failure despite the fixture having changed, then renders the latest cold sample with no extra sensor transactions. Ctrl+C returns the local prompt.
- The full gate also checks UART3 registration and modeled configuration, fixed console routes, inactive input rejection, local versus remote native FinSH editing, partial command preemption, explicit close, and claimed/unclaimed 60-second lease expiry.

`summary.json` lists guest-time windows, cases, and input/evidence hashes. `*.uart` and `*.ble.uart` contain raw USART1 and USART3 output respectively. `monitor.log` retains the raw Renode diagnostics.

## ESP production bridge interop

Use a compatible frozen ESP source tree and a host GCC. The probe compiles production `dx32_bridge.c` with the ESP project's fake SDK and uses the real discovery, write, notification, read, and disconnect paths:

```sh
python -B tests/renode-ble/esp_interop.py prepare --esp-root ESP_SOURCE --cc HOST_GCC --out ESP_BUILD
python -B tests/renode-ble/run.py --renode RENODE_EXE --elf CANDIDATE_ELF --expect-sha256 SHA256 --profile candidate-128k --remote-air-command-file ESP_BUILD/ffe1-air-status.bin --out RENODE_EVIDENCE
python -B tests/renode-ble/esp_interop.py check --build ESP_BUILD --renode-evidence RENODE_EVIDENCE
```

`prepare` captures the actual `air ble status\r` FFE1 write. The full Renode gate snapshots this file and injects the bytes into the claimed UART3 native MSH; the claim (Ctrl+]) is a separate phase. `check` verifies the injected status bytes in the Monitor script, then feeds the untouched UART3 captures into production ESP bridge receive callbacks at the simulated FFE2 notification boundary. The captures include native shell edit/reply bytes and three asynchronous `@AIR` lines. The gate splits within `@AIR ` and within `"temp_centi"`, requires byte-for-byte reconstruction, and checks that disconnect drops a queued stale fragment. The Python test oracle, not the ESP firmware, decodes the v2 JSON.

### Historical RED

The pre-periodic `f629e11` 128 KiB DX32 ELF (SHA-256 `e6c733c2a2747127e2a17fee7a066007b733eedf04916edff1b1f9b8af5cdaca`) boots under the new `--telemetry-only --profile candidate-128k` gate and fails at `first-snapshot-muted`: zero sensor requests in the first sampling window. Prior one-shot v1 `air send` runs are historical evidence only.

## Interactive Renode

Use the same standalone command with `--interactive`. In the Monitor run `uart_connect sysbus.usart1`; use `air ble enable` to start emission or `ble msh on` to arm remote MSH. Escape twice returns to the Monitor; `uart_connect sysbus.usart3` shows raw UART3 output. Send Ctrl+] to claim; if the terminal intercepts it, return to the Monitor and run `sysbus.usart3 WriteChar 0x1d` before reconnecting. Escape twice and `quit` exits Renode.

The gate does not verify USB CDC, radio/GATT behavior over the air, electrical timing, or physical sensor accuracy.
