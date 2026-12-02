# Renode: DX32 serial, MSH, and air telemetry

Use the exact uninstrumented BLE-enabled Standard RT-Thread ELF and its SHA-256. Supply the executable for the project's Renode 1.17.1 and a new evidence directory:

```sh
python tests/renode-ble/run.py --renode RENODE_EXE --elf CANDIDATE_ELF --expect-sha256 SHA256 --out NEW_DIR
```

The default profile is `portable-64k`: 64 KiB Flash and 20 KiB SRAM. Use `--profile candidate-128k` only for an image explicitly built for a target whose full 128 KiB Flash is independently verified. That profile keeps the 20 KiB SRAM bound. Neither profile verifies physical capacity. The existing `tests/renode-air/run.py` and watch handoff gate still default to 64 KiB and do not gain USART3.

## ESP integration input and captures

Pass `--remote-air-command-file ESP_FFE1_WRITE_BIN` to replay the exact ESP central GATT write bytes into USART3 in both remote telemetry checkpoints. The file must contain exactly `air send` followed by one CR (`0x0d`), with no LF, claim byte, or other bytes. The separate `remote-claim-ble` checkpoint supplies the required Ctrl+] (`0x1d`). The runner snapshots the source input as `remote-air-command.bin`, checks its SHA-256 against the original after execution, and records both in `summary.json`. Without the option the runner sends the fixed command from its standalone test fixture.

All `*.ble.uart` files contain raw USART3 TX bytes. The matching `*.uart` files capture USART1 independently. Consumers must read them in binary mode:

| Checkpoint | Raw evidence | What to expect |
|---|---|---|
| `local-authorize-ble` | `local-authorize-ble.uart`, `local-authorize-ble.ble.uart` | Local arm reply and prompt; no bytes on USART3 yet. |
| `remote-claim-ble` | `remote-claim-ble.ble.uart` | Native fresh prompt after Ctrl+], on USART3 only. |
| `remote-native-edit-*` | `remote-native-edit-partial.ble.uart`, `remote-native-edit-complete.ble.uart` | Raw command editing, ANSI clear-screen reply, and prompt match USART1 byte-for-byte. |
| `remote-air-send` | `remote-air-send.ble.uart` | Native command echo/reply and exactly one `@AIR` line, `2264` / `2451` / `522`; terminal traffic intentionally remains in the capture. |
| `remote-air-send-partial-null` | `remote-air-send-partial-null.ble.uart` | Native command echo/reply and exactly one `@AIR` line with `null` temperature and RH (bad AHT20 CRC), and `522` ppm. |
| `local-air-send*` | Corresponding `*.ble.uart` files | Only the exact LF-terminated telemetry record, no shell output. These cases also cover silent SC8, both readings unavailable, and cold recovery. |

The other checkpoints verify registered UART3, its modeled configuration and RX idle pull-up, and fixed console routing from both inputs. They also check silent UART3 boot, rejection before claim or after revocation, local UART priority during a partial BLE line, local editing after preemption, local-only arming, explicit close, and the 60-second timeout with and without a claim. SC8/AHT20 fixture transcripts verify one sample per telemetry command and no sample for inactive or aborted peer input. `summary.json` records input and evidence hashes. The raw monitor log retains USART TC-clear warnings and other diagnostics.

### Historical RED

Use the committed `fd46ae70c94b3ccdc638473139bbe97845192082:air/rtthread-blue-pill-air.elf` (SHA-256 `23475ea6da6b756caa71e57d8aaf79e5364ec2293a5ff169599a2682e6c15307`) exported byte-for-byte. Add `--telemetry-only` to the standalone command: the historical image has no USART3 driver, so this runs local ingress and fails on `air: unknown subcommand`, not on attempting to inject into a disabled receiver.

## Interactive Renode

Use the same command with `--interactive`. In the Monitor run `uart_connect sysbus.usart1`; type `ble msh on` on the local shell. Press Escape twice to return to the Monitor, then run `uart_connect sysbus.usart3` and send Ctrl+]. In the event the host terminal intercepts it, leave the UART view and run `sysbus.usart3 WriteChar 0x1d` in the Monitor before reconnecting. Press Escape twice and enter `quit` to exit. The interactive terminal uses Renode's built-in UART view; model warnings are hidden, not guest bytes.

This exercises the emulated UART/interrupt paths, not GATT or RF, signal timing or physical sensor accuracy. USB CDC is not modeled in this fixture; only the USART1 local route is exercised. The ESP parser or controller must be verified separately with these captures.
