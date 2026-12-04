# STM32F103C8T6 Blue Pill — RT-Thread + MSH

**Start here:** [接线说明](WIRING.md) · [可复现构建 / 依赖](BUILD.md) · [`air` 命令验收](tests/renode-air/README.md) · [可选 BLE MSH 认证](BLE-AUTH.md).

Build from the tracked [RT-Thread source](workspace/rt-thread/). Older sections record previous board runs; local captures, caches, and deployment receipts are not dependencies and are not tracked.

## License

Unless otherwise noted, original code and documentation for this project are licensed under the [MIT License](LICENSE). Vendored third-party code, including [RT-Thread](workspace/rt-thread/LICENSE), retains its own licenses and notices. Firmware images that include ST USB Device middleware remain subject to the applicable [ST SLA0044 terms](LICENSE-ST-SLA0044.txt).

## Protocol terminology

**BPM** stands for **Blue Pill Messaging Protocol**. **BPM1** denotes version 1 of BPM, the authenticated messaging protocol currently carried over the DX32 BLE/UART byte stream. The protocol name is independent of any particular application (including humidifier control); BPM1 authenticates traffic but does not encrypt it.

See [BLE-AUTH.md](BLE-AUTH.md) for the protocol specification. [shell-client](shell-client/) is the general-purpose Shell client for Web and Android. Android additionally supports [BPM1 over a TCP tunnel](shell-client/README.md#tcp-tunnel).

## Repository layout

- [workspace/rt-thread/](workspace/rt-thread/): active RT-Thread BSP and firmware source. Local toolchains and dependencies live beside it under `workspace/`.
- [tests/](tests/): host and Renode checks.
- [shell-client/](shell-client/): general-purpose BPM Shell client (Web and Android).
- [tools/](tools/): BLE shell and host utilities; see [BLE-AUTH.md](BLE-AUTH.md) and [BLE-INTEROP.md](BLE-INTEROP.md).
- [editor/](editor/README.md): clangd setup and database helper.
- [archive/](archive/README.md): frozen firmware, regression fixtures, and historical experiments.

Use [BUILD.md](BUILD.md) for the current BSP. Rebuilding old one-shot releases requires their historical BSP/configuration; the active tree is not a substitute.

## Reuse the Blue Pill Flash capacity test

`blue_pill_flash_capacity.py` defaults to a read-only size-register check. Run the following from this directory in PowerShell. Use the single attached ST-LINK's actual serial (`STM32_Programmer_CLI.exe -l st-link`). The optional `--cube` and `--openocd` flags override the local tool paths.

```powershell
python .\blue_pill_flash_capacity.py --probe-serial 'YOUR_ST_LINK_SERIAL'
```

Only on a board for which you have authorized erase/write testing, add `--write-test` and give the exact installed raw BIN. Example for the build currently documented below:

```powershell
python .\blue_pill_flash_capacity.py --probe-serial 'YOUR_ST_LINK_SERIAL' --write-test --firmware .\archive\flashinfo-128k\rtthread-nano-msh-stm32f103c8-st-cdc-flashinfo-128k.bin
```

The write test refuses an unknown lower image or nonblank upper Flash. It backs up the board, probes the last page, verifies two upper-block patterns without changing the lower block, restores the pre-test bytes, and sends reset. Do not unplug the board or use another SWD client during the run. Keep `capacity-test-runs/` private: it can contain raw Flash snapshots. If the script reports that restoration could not be confirmed, retain the backup and logs and investigate before erasing anything else.

## `air` command (standard RT-Thread, installed and boot-verified)

The installed firmware is frozen at `archive/air/rtthread-blue-pill-air.elf` and `.bin`. `aht20` and `sc8` are registered devices, not MSH commands; use `air` to read both. See [the archived air release notes](archive/air/README.md) for the SWD readback and boot checks, the Renode acceptance steps, and the remaining physical tests.

## Combined sensor commands (previous deployment)

The combined release ELF/BIN are in `archive/sc8-aht20/`; `tests/verify_sensor_image.py` checks the load image, MSH exports and unchanged software-AHT20 source. The authorized SWD deployment erased only pages 0–54, independently verified all 56,012 image bytes and the unchanged remainder of Flash, and confirmed the new boot vectors and advancing RT-Thread scheduler tick after reset. The untracked receipt was recorded at `sc8-aht20/board-deployment/20261201-005924-197034-program/receipt.json`. Sensor readings and the physical MSH transport are separate acceptance checks.

| MSH command | Behavior |
|---|---|
| `sc8` | Send `64 69 03 5E 4E` once to SC8 over USART2 at 9600 8N1 (PA2 TX / PA3 RX); scan for a 14-byte reply, check CRC16-Modbus, and print the device-reported CO2 in ppm. Flag out-of-spec readings without clamping them. The first query disables the module's automatic UART stream until the sensor is power-cycled. This command does not calibrate or power-cycle the sensor. The old `co2` name is not exported. |
| `aht20_hw` | Trigger one AHT20 conversion using STM32 hardware I2C1 (PB6 SCL / PB7 SDA, 100 kHz, 7-bit address `0x38`), validate the frame CRC, and print ambient temperature and humidity. Return with I2C1 and the pins released. |
| `aht20` | Existing software I2C version, unchanged. |
| `temp` | Existing on-chip temperature command, unchanged. |

Renode evidence for this candidate: [SC8 target Unity and release gates](tests/renode-sc8/README.md) and [hardware/software AHT20 release regression](tests/renode-aht20-hw/README.md). The release gate explicitly verifies that `co2` is rejected without sending a sensor request. These are emulated checks, not physical-board acceptance.

## AHT20 one-shot MSH command (build candidate, not installed)

Run `aht20` at the MSH prompt after installing the candidate. After the initial bus and sensor checks pass, `aht20` triggers one fresh conversion, validates the data CRC, prints one temperature/humidity line and returns. If a check fails it prints one error and returns without a reading. It does not start a background thread. The existing `temp` command continues to report the MCU die temperature. The sensor tested on this board uses PB6/SCL, PB7/SDA and 7-bit address `0x38` with bus pull-ups. This command requires the sensor to report its calibrated status; it does not reset or recalibrate it.

The historical one-shot BSP built `applications/aht20_once.c`. The standalone BIN and ELF are in `archive/aht20-one-shot/`; the later combined sensor release used the same software-AHT20 source.

### Standard firmware test workflow: Renode + Unity

Keep Renode checks focused on core Blue Pill workflows and high-risk changes. For a new or substantially changed sensor path, boot the unmodified release ELF and smoke-test the affected MSH command over emulated USART1. Run the separate target-side Unity ELF only if it covers critical logic that the release smoke test misses. For a rename or text-only change, start with a build and linked-symbol/static checks; if runtime confirmation is needed, smoke-test the changed command contract only. The full suites below remain available for broader regressions; they are not mandatory for every edit. Add test-only models or fakes only for interfaces Renode lacks; do not substitute a native Windows executable or inject an expected response into UART.

From this ops directory:

```powershell
python .\tests\renode\run_unity.py --elf .\archive\aht20-one-shot\renode-unity\rtthread-blue-pill-aht20-unity-renode.elf --out .\tests\renode\out\unity-new --command aht20_unity --tests 7
python .\tests\renode\run_tests.py --out .\tests\renode\out\release-new
```

Use fresh `--out` directories. The example boots the frozen Unity ELF under `archive/aht20-one-shot/renode-unity/`. To rebuild it from the corresponding historical BSP, use `python .\tests\renode-unity\build.py --fetch`; the new ELF goes to `tests/renode-unity/out/unity/` by default. Neither ELF is a physical firmware candidate. Renode v1.17.1 verified 7 Unity cases and 16 original-firmware checks on the emulated USART1 route. See `tests/renode/README.md` for model setup, the verified output paths, and simulation limits. The Win32 host harnesses and their results are archived under `archive/aht20-one-shot/host-testing-history/`; they are not the active test entry point.

## Rollback: `flashinfo` MSH command with 128 KiB linker region

`archive/flashinfo-128k/rtthread-nano-msh-stm32f103c8-st-cdc-flashinfo-128k.bin` is the preceding byte-matched rollback image. `flashinfo` reads the STM32 flash-size register and reports capacity in KiB, base, and inclusive last address; the command itself is read-only. The historical BSP built `applications/flashinfo.c`. That deployment erased only pages 0–48; an independent SWD readback matched all 49,680 programmed bytes, and a separate reset completed. Untracked evidence was recorded at `flashinfo-128k/deploy-{program,readback,reset}.log`.

The connected board's extra 64 KiB (`0x08010000`–`0x0801FFFF`, pages 64–127) passed erase, two complementary address-dependent program/readback passes, and byte-for-byte restoration. The lower 64 KiB matched the original in both passes. The original flash contents were restored and the preceding firmware's boot vector and advancing RT-Thread scheduler tick were observed. This applies only to this board, not the STM32F103C8's nominal 64 KiB specification. The local `flashinfo-128k/capacity-verification.json` receipt is not tracked.

The historical `flashinfo-128k` GNU linker configuration allowed 128 KiB Flash and retained 20 KiB SRAM. The 96 KiB probe linked and the 129 KiB probe failed. Its actual firmware fit in the lower 64 KiB and its BIN is byte-identical to the earlier candidate (local, not tracked). This historical configuration is separate from the active standard `air` build's portable 64 KiB linker budget. See [`archive/flashinfo-128k/SHA256SUMS`](archive/flashinfo-128k/SHA256SUMS). The `build.log`, `link-limit-128k.log`, `image-verification.log` and `flashinfo/output-verification.log` are historical local records, not tracked files.

## Rollback: one-shot die temperature / Nano + MSH / STM32Cube USB CDC

`archive/temperature-one-shot/rtthread-nano-msh-stm32f103c8-st-cdc-temp-once.bin` (49,416 bytes; see `SHA256SUMS`) adds only the synchronous `temp` command. It performs one conversion, prints estimated die temperature and ADC counts, then returns to MSH. No sampling thread or streaming mode. To reproduce, copy that directory's `die_temperature.c` into the v2 BSP `applications/` directory and use the same build configuration.

The v2 rollback image matched a pre-write SWD readback, and the additional Flash sector 48 was blank. The 100 kHz attempt was incomplete; the 50 kHz retry (`program-temp-once-retry-50.log`) erased only sectors 0–48, passed CubeProgrammer verification, and all 49,416 bytes matched an independent readback. After reset the boot alias matched the new image and the RT-Thread tick advanced (`postboot-options.log`, `boot-tick-*.log`). USB CDC `1209:0004` was not present on Windows during the post-flash checks; a physical `temp` reading is pending. Once the board's own USB data port is connected and no terminal holds it, run `archive/temperature-one-shot/verify_windows_temp_once.py` with a new log path, using the existing pySerial environment.

## Rollback: SRAM-optimized v2 Nano + MSH / STM32Cube USB CDC

`archive/sram-optimized-v2/rtthread-nano-msh-stm32f103c8-st-cdc-sram-v2.bin` is the preceding byte-verified rollback build (48,908 bytes; SHA-256 `89b28f5cca983b86365c07294cf91527acb5c7fe20b4b6f17b9d8809154ceb89`). The MSH stack dropped from 2,048 to 1,280 bytes and USB worker stack from 1,024 to 640 bytes; USB queues, main stack, overflow checks, and commands were unchanged. Heap pool 10,976 bytes, used 3,072, available 7,904 (+1,152). `before.json` / `after.json` report measured SWD stack watermarks (MSH 472/1,280, USB worker 156/640). `program-retry-100.log` records successful flash verify after the 400 kHz requested SWD attempt failed; `after-msh.log` records 60 replies and six agreeing `free` samples on Windows COM6. Android host/OTG not yet re-tested. To rebuild use this directory's `rtthread.config` and `st_cdc_console.c` in the documented ST worktree.

## Previous: first SRAM-optimized Nano + MSH build

`archive/sram-optimized/rtthread-nano-msh-stm32f103c8-st-cdc-sram-optimized.bin` is the previous Flash-verified build (48,908 bytes; SHA-256 `2091f57054790e7ea1a267aec875d5415100959014fdab2d832d5a7c8d9f0416`). Within 20 KiB SRAM, 9,888 bytes are reserved by the linked image (including the system stack), and the heap pool is 10,592 bytes. Shrinking only the main and MSH stacks (2,048 to 768 and 4,096 to 2,048 bytes) increased measured heap availability from 3,424 to 6,752 bytes. USB buffers, OS overflow checks, commands and SRAM/Flash region limits did not change. `before.json` and `after-stress.json` in `sram-optimized` record read-only SWD measurements; the latter measured 472/2,048 and 220/768 peak observed stack use. `windows-msh-regression.log` records 25 end-to-end MSH replies over COM6. Android OTG remains untested. Build from the previous STM32Cube source and substitute `archive/sram-optimized/rtthread.config` for the BSP `.config`, then regenerate `rtconfig.h` and rebuild.

## Previous: STM32Cube USB CDC — Windows round trip verified

The untracked previous build was `st-cdc-local-tests/rtthread-nano-msh-stm32f103c8-st-cdc.bin` (48,908 bytes, SHA-256 `7816d36ffe9bddecd85644844177e9b4b6180193e4234e588979802fc702a4f7`). The file passed flash verification and booted from Flash. Windows enumerates `1209:0004` as `COM6`; `help` completed twice after opening and reopening the port, and `version` reported RT-Thread Nano 5.3.0 with DTR and RTS explicitly off. See `st-cdc-local-tests/program.log`, `windows-msh-help.log`, `windows-msh-reopen.log`, and the [tracked build receipt](archive/st-cdc-local-tests/BUILD-RECEIPT.txt). Android OTG has not been physically verified. Keep the ST middleware and the shared test VID/PID local.

## Previous: TinyUSB diagnostic builds

The last TinyUSB diagnostic image was the untracked `usb-cdc-tinyusb021-mps16/rtthread-v5.3.0-nano-msh-blue-pill-usb-cdc.bin` (SHA-256 `5894bcc1d4ba79d634820916b857713458be2aaa298f579980070a4a36a5fa16`; TinyUSB 0.21.0, separate bulk endpoints, 16-byte MPS). The board enumerates in Windows as COM5 (`1209:0002`), but Windows has not received a complete MSH reply. A Windows USB-UCX trace on the 64-byte configuration confirmed both successful control requests (including DTR) and successful six-byte bulk OUT, followed by bulk IN `USBD_STATUS_BABBLE_DETECTED` (`0xC0000012`), interrupt IN `USBD_STATUS_XACT_ERROR` (`0xC0000011`), and recovery reconfiguration. The same two IN failures were observed with TinyUSB 0.20.0. Reducing the bulk MPS to 16 did not restore MSH replies. SWD previously showed MSH output in the TX buffer. Android USB-host testing is pending. The device ID is private-test-only.

## Previous: UART-only image

Use `rtthread-v5.3.0-nano-msh-blue-pill-crt-fixed.bin` (35,024 bytes; SHA-256 `93c7288bbe2703d94799f4770f49d6481bdfb39b951771a30139fe81fbec8146`). The other images in this directory are superseded. The final image uses a 64 KiB Flash link limit and was written at `0x08000000`. See `program-nano-crt-fixed-20261128.log` for the byte verification and `runtime-nano-20261128.log` for the live reset vector, scheduler ticks, USART1, and fault-register checks. RDP was disabled after the authorized erasure of the old U2F firmware/data.

## Build inputs

- RT-Thread v5.3.0 `99428a1e7f7447955aa860f7c969273a12095b8f`, `bsp/stm32/stm32f103-blue-pill`, plus `nano-msh-build.patch`.
- Packages in BSP `packages/`: `CMSIS-Core-latest` at `39d8e01f0be84b83a8f11d33756e82ce1ef07a84`; `stm32f1_hal_driver-latest` at `33d7e00b88c4e22ca1ac726776fe1242ade5c8b3`; `stm32f1_cmsis_driver-latest` at `d275cfee1c71115bd30ed71547629a92665e2000`. Copy `packages.Kconfig` and `packages.SConscript` to `packages/Kconfig` and `packages/SConscript`. Set `RTT_EXEC_PATH` to the Arm GNU Toolchain 14.3.Rel1 bin directory; use Python 3.12 and SCons 4.11.1 from the BSP directory.

## Runtime acceptance

- BOOT0=0, BOOT1=0. The real MCU booted from Flash and initialized MSH and USART1. Windows and Android command/reply are still pending.
- Use a 3.3 V logic USB-to-TTL adapter, RX to PA9, TX to PA10, and GND to GND. Do not connect adapter VCC if the board is separately powered. Use 115200 8N1, no flow control. Require a prompt and a complete reply to `help` from both hosts. Android uses USB host/OTG with an app compatible with the adapter. The existing `COM3` was identified as the unrelated Zephyr ESP32-S3, not the STM32 console. The STM32 board's Micro-USB is not a console with this image.
