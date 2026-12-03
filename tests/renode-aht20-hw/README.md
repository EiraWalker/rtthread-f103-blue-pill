# Renode hardware AHT20 verification

This is a historical suite. The current `air` firmware no longer builds or registers `aht20_hw`; test that removal with [the current air gate](../renode-air/README.md). Neither gate connects to or flashes the physical board.

From the project root, rerun the release suite on the frozen `sc8-aht20` ELF:

```powershell
python tests/renode-aht20-hw/run.py release
```

The runner loads the frozen ELF from `archive/sc8-aht20/`, checks its digest, and writes new runs under `tests/renode-aht20-hw/out/` by default; evidence packets include the actual ELF/BIN digests, Renode version, raw USART1 output and model/monitor logs. You can use `run.py unity --elf PATH` with an existing historical Unity ELF. To rebuild it, `build_unity.py` requires a historical BSP containing both standalone AHT20 commands, not the current `air` BSP.

## Historical results (untracked evidence paths)

- `co2-aht20/renode-aht20-hw/unity-pass/summary.json`: **9/9 Cortex-M3 Unity tests passed**, through the actual MSH dispatcher. The corresponding build manifest is in `unity-build-2/`.
- `sc8-aht20/renode-aht20-hw/release-dadsvs6v/summary.json`: **12/12 release cases passed**, with the exact `sc8-aht20` release ELF over virtual USART1. `aht20` succeeded before and after the hardware cases, and every tested command returned the MSH prompt.
- `co2-aht20/renode-aht20-hw/release-co2/summary.json`: **12/12** on the earlier exact candidate.
- `co2-aht20/renode-aht20-hw/legacy-suite/summary.json`: the untouched original GPIO software-AHT20 suite passed **16/16** on its separately pinned ELF.
- Renamed release BIN: `d0930fb19750bc81b5d507fcf7b8fe58d764895761670238d61f25b20771175b`; verified byte-for-byte against `arm-none-eabi-objcopy -O binary` on the tested ELF.

The hardware success case receives status `18`, sends exactly one `AC 33 00` to the sensor at 7-bit address `0x38`, reads one busy frame and then the full `18 3E BD 25 CF BD E1` sample, and prints `Temperature: 22.64 C, Humidity: 24.51 %RH`. The malformed frame changes the last byte to `E0`, must print `aht20_hw: CRC mismatch`, and must not print a reading. Checks also cover bad arguments, an uncalibrated sensor, five bounded busy reads without retriggering, held SCL, simulated device removal, and restoration of RCC, AFIO, GPIO mode and latch state, including a pre-enabled GPIOB clock and an unrelated PB3 configuration.

## Stock Renode limits

The overlay adds stock `STM32F1_I2C` and a sensor implementing Renode's `II2CPeripheral`, with no replacement I2C controller or HAL. The hardware fixture watches the peripheral transactions and verifies PB6/PB7 AF open-drain, disabled remapping, and gated clock configuration. The release monitor captures CPU writes to CCR `0xB4` and TRISE `0x25` with APB1 at 36 MHz, which program standard-mode 100 kHz; Renode marks CCR and TRISE as unhandled, so this is register-programming evidence, not a measurement of SCL timing. The old software GPIO fixture predates AF open-drain and logs its known mode warning; the hardware cases must not create any actual transactions on the GPIO fixture.

Removing the simulated target at `0x38` requires a fixture-side stock-controller reset to discard its cached child, and the stock controller returns SR1 `0x400` (AF) for only the first SR1 read. The STM32 HAL reads SR1 first to test ADDR and then again for AF; stock Renode clears the flag before the latter read. The observed and asserted outcome is therefore `aht20_hw: I2C1 timeout` with no sensor traffic, rather than a verified `no ACK at 0x38` message. See `stock-release-3/monitor.log` for the first/second SR1 trace. The physical NACK timing, electrical bus operation, and physical hardware remain untested.
