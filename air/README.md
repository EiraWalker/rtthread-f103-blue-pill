# Blue Pill `air` firmware

On December 1, 2026, this build was flashed to the physical Blue Pill over SWD. Independent readback matched all 56,216 image bytes and confirmed no changes outside pages 0–54. After reset, the Flash boot vector matched and the RT-Thread tick advanced. The local record is `board-deployment/20261201-155321-348001-program/receipt.json`. Physical MSH and sensor readings are not verified by this deployment.

## MSH

| Command | Output |
|---|---|
| `air` | A fresh `INDOOR ENVIRONMENT` dashboard: temperature, relative humidity and CO₂ in aligned columns with color-coded ratings. |
| `air sensor` | A `SENSOR READINGS` table with cyan sensor names, white parameters and right-aligned values, and gray units. AHT20 is printed once for both rows; no ratings are shown. |
| `air classify` | All rating thresholds with the same rating colors as the dashboard. Each middle interval includes its lower bound and excludes its upper bound. |
| `air watch` | An immediate dashboard, then a new sample every 5 seconds. The right side of the header shows elapsed time (`HH:MM:SS`). Send Ctrl+C (byte `0x03`) to return to MSH; a USB console handoff also ends the watch. The current bounded sample can finish first. |
| `air help` | Usage, without polling either sensor. |

Use a monospaced terminal with ANSI 256-color support and a dark theme for the intended appearance. Both views share the same title, rule, and row renderer. Dashboard rules are 56 columns wide; sensor table rules are 50. No cursor movement or screen clearing is used. A failed metric displays `N/A` (`Unavailable` in the dashboard rating column); errors and SC8 range warnings appear below either table. The old double-hyphen subcommands are rejected. The host runner's own options (such as `--interactive`) have not changed.

The command uses AHT20 software I²C on PB6/PB7 and the SC8 query protocol over USART2 on PA2/PA3. The standalone `aht20_hw` hardware-I²C diagnostic is not included in this image. The first SC8 query stops that module's unsolicited UART stream until its next power cycle. One failed sensor does not suppress the other's fresh result. Invalid sensor frames are never rated; a CRC-valid SC8 result outside the module's specified range is printed and flagged.

## Source and release

In `workspace/rt-thread-temp/bsp/stm32/stm32f103-blue-pill/applications/`, `drivers/` owns sensor protocols, `environment/` owns acquisition orchestration and the rating tables, and `commands/env_cmd.c` owns MSH argument handling and presentation. `air classify` displays the same threshold table consumed by the classifier. AHT20 classifications use the displayed hundredths, not floating-point calculations.

`image-verification.json` records the exact ELF/BIN checksums and compiled inputs. `build.log` records the build. `driver-baseline/` preserves the previous command sources; historical test builders that expect the old command exports are not validators for `air`.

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
