# Blue Pill `air` — pre-flash candidate

The physical board still runs the previously deployed `sc8` release. This build has not been flashed.

## MSH

| Command | Output |
|---|---|
| `air` | A fresh sample: temperature, relative humidity, and CO₂ on separate lines with their ratings. |
| `air --sensor` | Raw readings in separate `aht20:` and `sc8:` blocks, without ratings. |
| `air --classify` | All three rating tables. Each middle interval includes its lower bound and excludes its upper bound. |
| `air --watch` | An immediate report, then a new sample every 5 seconds. The header is elapsed watch time (`HH:MM:SS`), not wall-clock time; this build has no configured calendar clock. Send Ctrl+C (byte `0x03`) to return to the MSH prompt; a USB console handoff also ends the watch. The current bounded sample can finish first. |
| `air --help` | Usage, without polling either sensor. |

The command uses the existing AHT20 software I²C on PB6/PB7 and SC8 query protocol over USART2 on PA2/PA3. The first SC8 query stops that module's unsolicited UART stream until its next power cycle. One failed sensor does not suppress the other's fresh result. Invalid sensor frames are never rated; a CRC-valid SC8 result outside the module's specified range is printed and flagged. `aht20_hw` is still available for separate hardware-I²C diagnostics.

## Source and release

In `workspace/rt-thread-temp/bsp/stm32/stm32f103-blue-pill/applications/`, `drivers/` owns sensor protocols, `environment/` owns acquisition orchestration and the rating tables, and `commands/env_cmd.c` owns MSH argument handling and presentation. `--classify` displays the same threshold table consumed by the classifier. AHT20 classifications use the displayed hundredths, not floating-point calculations.

`image-verification.json` records the exact ELF/BIN checksums and compiled inputs. `build.log` records the build. `driver-baseline/` preserves the previous command sources; historical test builders that expect the old command exports are not validators for `air`.

## Renode acceptance (PowerShell)

```powershell
Set-Location 'E:\EmbeddedLearning\rtthread-f103-blue-pill'
python .\tests\renode-air\run.py --expect-sha256 65a45fddb93469bf94944c77a0819d1e580706cd4020ba8ea34b6dc8de881633
```

This runs the exact release ELF against emulated AHT20 and SC8 peers. It sends input to the real MSH through emulated USART1; it does not use ST-LINK, write Flash, or test the board's USB cable, real sensor readings or sensor accuracy. The runner prints the evidence directory and keeps the monitor log, raw UART and digest-bound JSON summary there.

To verify it manually:

```powershell
python .\tests\renode-air\run.py --interactive
```

See the board's output in the **USART1 analyzer**. When it shows `msh >`, enter these lines one at a time in the **Renode Monitor** (the original terminal):

```text
air_send "air"
air_send "air --sensor"
air_send "air --classify"
air_send "air --help"
air_send "air --watch"
```

Wait for `elapsed 00:00:05`, then enter `air_stop` to send Ctrl+C to the board; `quit` closes Renode and flushes the capture. The default simulated readings are 22.64 C, 24.51 %RH and 522 ppm. Alternative repeating fixtures and the negative control are in [tests/renode-air/README.md](../tests/renode-air/README.md).

### Verified results

- `renode-user-check/summary.json`: 16/16 checkpoints passed against the release ELF, including rating, raw output, thresholds, former command rejection, independent sensor failures, range warnings and watch cancellation.
- `renode-user-interactive-repeat/interactive.uart`: all five entry points exercised from the interactive Monitor; the second watch report appeared at `00:00:05` and `air_stop` restored the MSH prompt.
- `handoff-red-v2/summary.json` and `handoff-green-v2/summary.json`: the old watch kept sampling after injected CDC handoff; the corrected watch yielded to FinSH, which cleared the flag and answered `air --help`. This checks the firmware's software handoff through USART1, not physical USB enumeration. Tick-wrap arithmetic was reviewed, not emulated.
