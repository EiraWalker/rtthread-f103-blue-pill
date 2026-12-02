# Blue Pill ↔ DX32-PM1AT ↔ ESP-IDF

## Receiver contract (version 1)

This file specifies the STM32 sender and the interface the independent ESP-IDF receiver should use. Physical module settings and the over-the-air path still need a bench check. Do not reuse a custom Zephyr console service UUID for this peripheral.

- Roles: Blue Pill is wired to a DX32-PM1AT configured for UART transparent mode (BLE peripheral). ESP32 running ESP-IDF is the BLE central. The factory short UUIDs are **FFE0** (service), **FFE1** (central writes to Blue Pill), and **FFE2** (Blue Pill notifies central). Discover the characteristics, subscribe to FFE2, and select the intended module by actual identity verified on the bench, not UUID alone. A short UUID expands using `0000xxxx-0000-1000-8000-00805f9b34fb`. Existing hardware with customized UUIDs must use its read-back configuration.
- FFE1 and FFE2 carry a **byte stream**. BLE notification boundaries and UART driver reads are not records. The Blue Pill operator first runs `ble msh on` on the local console to arm a 60-second window. Through FFE1, send Ctrl+] (`0x1D`) to claim the native shell and wait for its fresh `msh >` prompt before sending a command. Then write the command bytes and a final CR (`0x0D`) to FFE1. Preserve guest echo, prompts, and ANSI; do not send unsolicited commands before local authorization. The claim byte selects a transport inside the local window; it is not Bluetooth pairing or authentication.
- `air send` requests one fresh sample. The data record is one LF-terminated ASCII line: literal `@AIR `, then JSON. Example (no CR):

  ```text
  @AIR {"v":1,"temp_centi":2264,"rh_centi":2451,"co2_ppm":522}
  ```

- `v` is protocol version 1; `temp_centi` is signed hundredths of °C; `rh_centi` is hundredths of percent RH; `co2_ppm` is integer ppm. Missing/unavailable fields from a failed sensor are JSON `null` (one AHT20 conversion supplies both temperature and RH). Do not interpret `null` as zero. A CRC-valid out-of-spec SC8 reading remains unclamped. No timestamp and no BLE-level delivery acknowledgment are assumed.
- When telemetry is interleaved with shell output, match the literal `@AIR ` at line start and parse only the bounded, complete LF-terminated record. A receiver may accept CRLF too. Clear partial records at disconnect, cap the line buffer, and reject malformed, oversized or unknown-version packets. Process ordinary shell bytes independently; a notification can contain several lines, part of one line, or only ANSI/echo bytes.

## End-to-end simulation acceptance

Use the real Blue Pill ELF in Renode and the ESP-IDF receiver's production DX32 bridge. Substitute the radio boundary: FFE1 writes from the ESP client become UART3 RX bytes, and raw UART3 TX bytes become FFE2 notifications. Preserve bytes in both directions; do not reconstruct a telemetry line from test expectations or from the separate UART1 console. The harness must split a real report across notification boundaries, including inside `@AIR ` and within a JSON field. If the ESP application simply forwards bytes, the test oracle decodes JSON after reading the production bridge; this is not a claim that the ESP firmware owns a JSON parser.

1. Before the local console grants BLE shell access, a remote MSH command must not execute. After local activation, issue `air send` from the ESP side, through FFE1. Verify native MSH output returns through FFE2 and the receiver accepts the fresh values 2264, 2451 and 522 from the Renode sensor fixtures.
2. Repeat with a failed AHT20 response. The receiver must retain the valid CO₂ value and represent temperature/RH as unavailable, not zero. Verify ordinary MSH traffic does not produce a telemetry event.
3. Close or preempt the BLE shell from the local console and confirm new remote commands are rejected, partial shell input is discarded, and the local MSH still works. Restart the simulated receiver link with an incomplete report queued; the next complete record must not incorporate bytes from the disconnected stream.

`python tests/renode-ble/receiver_notifications.py RENODE_EVIDENCE` exports JSON Lines of `{attribute,phase,index,hex,elf_sha256}` from the digest-verified native UART3 captures. It splits each captured stream into small notifications without parsing or rewriting shell/telemetry bytes. This is receiver input only, not a passing cross-component result. For the reverse direction the ESP transport test must emit the actual FFE1 bytes and the harness must feed them into the Renode UART.

The ESP-side host probe is `tests/renode-ble/esp_interop.py`. Run from the Blue Pill repository root, with the BLE candidate ELF and Renode 1.17.1 available:

```powershell
python .\tests\renode-ble\esp_interop.py prepare --esp-root ESP_PROJECT_ROOT --out ESP_EVIDENCE
python .\tests\renode-ble\run.py --profile candidate-128k --elf BLE_ELF --expect-sha256 ELF_SHA256 --remote-air-command-file ESP_EVIDENCE/ffe1-air-send.bin --out RENODE_EVIDENCE
python .\tests\renode-ble\esp_interop.py check --build ESP_EVIDENCE --renode-evidence RENODE_EVIDENCE
```

Use fresh evidence directories outside the tracked tree. `prepare` builds and exercises a snapshot of the other checkout's `main/dx32_bridge.c` with a fake NimBLE peer to emit `ffe1-claim.bin` and `ffe1-air-send.bin`. The Renode gate injects the ESP-produced air command bytes into UART3 and uses the documented claim byte during the authorization cases. `check` sends fragmented UART3 captures through the same compiled ESP bridge and verifies their raw bytes and sample values. It rejects a Renode run that did not take the ESP-produced command file as input.

If ESP firmware itself is not running under an MCU emulator, label this a cross-component simulation with a host-run production ESP receiver and mocked NimBLE radio callbacks. It validates the byte-level contract and the real Blue Pill firmware, not physical BLE discovery, pairing, latency or module UART electrical timing.

## Board wiring and bring-up

| Blue Pill | DX32-PM1AT bare-module pad | Function |
| --- | --- | --- |
| PB10 / USART3_TX | 2 / PB2 / RX | STM32 → module |
| PB11 / USART3_RX | 3 / PB3 / TX | Module → STM32 |
| GND | 1 / GND | Common ground |
| Regulated 3.3 V | 5 / VCC | Observe the actual carrier labels and power topology |

USART3 uses RT-Thread `uart3`, independent of USART1 console, USART2 SC8 and PB6/PB7 AHT20. The nominal module UART setting is 115200 8N1; verify any preconfigured unit non-destructively rather than writing persistent AT settings at boot. Pad 4 is a multiplexed mode/status/reset pin; this design does not connect it by default. Bench verification must prove BLE discovery, FFE1 writes and FFE2 notifications with the specific radio, not only the emulated STM32 UART.

Build using [BUILD.md](BUILD.md) in a separate checkout or source snapshot. In the Blue Pill BSP `.config`, set `CONFIG_BSP_USING_DX32_PM1AT=y`, then run `python -m SCons --pyconfig-silent` to regenerate `rtconfig.h`. `python -m SCons -j 8` keeps the 64 KiB linker limit; use `--profile portable-64k` for that ELF in `tests/renode-ble/run.py`. The optional `bluepill_flash_kib=128` build and `candidate-128k` test profile are for boards independently verified to have 128 KiB of usable Flash. Leaving the configuration unchanged builds the 64 KiB BLE-disabled variant.

Manufacturer: Shenzhen DX-SMART / 大熊智能, DX32-PM1AT instruction manual V1.1, linked in the manufacturer's Support section. Use transparent mode and disable UART status notices before arming MSH so module text is not passed into the native command editor. The STM32-side admission window is not BLE pairing or peer authentication; use a trusted bench setup and keep the remote shell closed otherwise.
