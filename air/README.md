# Blue Pill `air` firmware

The physical Blue Pill has **128 KiB of verified usable Flash**; see [`flashinfo-128k/capacity-verification.json`](../flashinfo-128k/capacity-verification.json). This standard RT-Thread build links and tests within the lower 64 KiB for compatibility with nominal STM32F103C8 targets. Its 63,800-byte image passed 30/30 Renode integration checks plus the FinSH console handoff test. On December 2, 2026 it was installed over SWD: independent readback matched the complete image, pages 63–127 were unchanged, and the RT-Thread tick advanced after reset. The local receipt is `board-deployment/20261202-054815-871710-standard/receipt.json`, separate from the preceding Nano deployment. Physical USB enumeration, MSH, and sensor readings remain unverified.

## MSH

| Command | Output |
|---|---|
| `air` | A fresh `INDOOR ENVIRONMENT` dashboard: temperature, relative humidity and CO₂ in aligned columns with color-coded ratings. |
| `air sensor` | A `SENSOR READINGS` table with cyan sensor names, white parameters and right-aligned values, and gray units. AHT20 is printed once for both rows; no ratings are shown. |
| `air classify` | All rating thresholds with the same rating colors as the dashboard. Each middle interval includes its lower bound and excludes its upper bound. |
| `air watch` | An immediate dashboard, then a new sample every 5 seconds. The right side of the header shows elapsed time (`HH:MM:SS`). Send Ctrl+C (byte `0x03`) to return to MSH; a USB console handoff also ends the watch. The current bounded sample can finish first. |
| `air help` | Usage, without polling either sensor. |

Use a monospaced terminal with ANSI 256-color support and a dark theme for the intended appearance. Both views share the same title, rule, and row renderer. Dashboard rules are 56 columns wide; sensor table rules are 50. No cursor movement or screen clearing is used. A failed metric displays `N/A` (`Unavailable` in the dashboard rating column); errors and SC8 range warnings appear below either table. The old double-hyphen subcommands are rejected. The host runner's own options (such as `--interactive`) have not changed.

The sensors are read-only RT-Thread devices named `aht20` and `sc8`, not MSH commands. Use `list device` to see their registrations. AHT20 uses the RT-Thread `swi2c1` bus on PB6/PB7 at address `0x38`; SC8 uses the RT-Thread Serial Framework's `uart2` on PA2/PA3 at 9600 8N1. The standalone `aht20_hw` hardware-I²C diagnostic is not included. The first SC8 query stops that module's unsolicited UART stream until its next power cycle. One failed sensor does not suppress the other's fresh result. Invalid sensor frames are never rated; a CRC-valid SC8 result outside the module's specified range is printed and flagged. STM32Cube USB CDC remains a separate console transport; it is not in the device list.

## Source and release

In `workspace/rt-thread-temp/bsp/stm32/stm32f103-blue-pill/applications/`, `drivers/` owns sensor protocols, `environment/` owns acquisition orchestration and the rating tables, and `commands/env_cmd.c` owns MSH argument handling and presentation. `air classify` displays the same threshold table consumed by the classifier. AHT20 classifications use the displayed hundredths, not floating-point calculations.

`image-verification.json` records the exact ELF/BIN checksums and selected source hashes. `driver-baseline/` preserves the previous command sources; historical test builders that expect the old command exports are not validators for `air`.

## Renode acceptance (PowerShell)

```powershell
Set-Location 'E:\EmbeddedLearning\rtthread-f103-blue-pill'
python .\tests\renode-air\run.py
```

This runs the exact release ELF against emulated AHT20 and SC8 peers. It sends input to the real MSH through emulated USART1; it does not use ST-LINK, write Flash, or test the board's USB cable, real sensor readings or sensor accuracy. The runner prints the evidence directory and keeps the monitor log, raw UART and digest-bound JSON summary there.

To verify it manually:

```powershell
python .\tests\renode-air\run.py --interactive
```

Connect to the virtual USART1 from the **Renode Monitor** in the original terminal:

```text
uart_connect sysbus.usart1
```

Press Enter if the `msh >` prompt is not visible yet. Type `air`, `air sensor`, `air classify`, `air help` or `air watch` directly in MSH. Press Escape twice to leave the UART connection, then type `quit` at the Monitor to exit. The default simulated readings are 22.64 C, 24.51 %RH and 522 ppm. Alternative fixtures and debugging steps are in [tests/renode-air/README.md](../tests/renode-air/README.md).

See the Renode runner's `summary.json` and raw `air-default.uart` for the current dashboard check. When a terminal viewer cannot render ANSI, the automated suite still validates the exact color/reset bytes and the visible column widths from the emulated USART1 stream.
