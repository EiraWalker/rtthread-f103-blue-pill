# Blue Pill: Renode UART/MSH tests

This suite boots the existing, unmodified `aht20-one-shot/rtthread-nano-msh-stm32f103c8-st-cdc-aht20-once.elf` (SHA-256 `08eb2615de71414c14f34b500b971e125428fdf8668ce0b8ec55d96cddd2651a`). It sends byte-paced commands to emulated USART1 RX and captures the firmware's TX bytes with Renode's file backend.[2] It does not rebuild the firmware, call its command handler directly, feed expected output to UART, or touch a physical board.

## Run

From the operation directory, with Python 3.10+ and Renode **1.17.1**:[1]

```sh
python3 tests/renode/run_tests.py
# Or choose a different Renode executable and a new evidence directory:
python3 tests/renode/run_tests.py --renode /path/to/Renode.exe --out aht20-one-shot/renode/another-run
# Recheck the saved receipt, monitor trace and UART bytes (no emulator needed):
python3 tests/renode/run_tests.py --verify-existing aht20-one-shot/renode/run-20261130-mmio
```

On the verified Windows host the default runner finds `workspace/renode-tooling/renode_1.17.1-portable/Renode.exe`. Download `renode-1.17.1.windows-portable.zip` from the official release and extract into `workspace/renode-tooling` to reproduce that layout. Release ZIP SHA-256: `226e7f984e9532847733ef3befe11063a225991e6ad7e7c1423d1f59edf2e744`.[1][5] No installation or Python packages are needed on the verified host. Other hosts were not tested.

## Verified run

The November 30, 2026 Windows run used Renode `1.17.1+20261123gite91f8232b` (`.NET 10.0.14`): **16/16 passed** on the unchanged release ELF. Evidence: [`summary.json`](../../aht20-one-shot/renode/run-20261130-mmio/summary.json), [`monitor.log`](../../aht20-one-shot/renode/run-20261130-mmio/monitor.log), generated [`run.resc`](../../aht20-one-shot/renode/run-20261130-mmio/run.resc), and 16 raw `.uart` captures in the same directory. These are release firmware integration checks, separate from the target-side Unity suite.

| Case | Asserted firmware output and bus behavior |
| --- | --- |
| Boot | Nano banner and one `msh >` prompt; no AHT20 traffic in the first 250 ms of virtual time with the fixture present. |
| Sensor absent | Address NACK, `aht20: no ACK at 0x38`, no trigger, prompt returned. |
| One-shot | `Temperature: 22.64 C, Humidity: 24.51 %RH`; exactly one `AC 33 00` trigger, one busy read and one completed frame. |
| Repeat | Same reading on a second invocation without resetting the sensor; exactly one new trigger, with a pre-enabled GPIOB clock and nonzero ODR latch preserved. |
| Bad CRC | One trigger and a corrupted frame; `aht20: CRC mismatch`, no measurement line. |
| Busy timeout | One trigger and exactly five busy polls; `aht20: measurement timeout`, no measurement line. |
| SCL / SDA held low (two cases) | `aht20: I2C bus held low`; no trigger. |
| Uncalibrated / initially busy (two cases) | Status is read once; `aht20: sensor not calibrated` or `aht20: sensor already busy`; no trigger. |
| NACK at trigger / frame read (two cases) | `aht20: I2C measurement command failed` or `aht20: I2C measurement read failed`. |
| Invalid argument | `Usage: aht20`, no GPIO bus transaction. |
| Recovery | After configuring a responding fixture, `Temperature: -12.50 C, Humidity: 75.00 %RH`; exactly one trigger. |
| Legacy `temp` | `die_est=25 C adc_raw=1775` with fixture ADC input. |
| Legacy `flashinfo` | 64 KiB; `0x08000000` to `0x0800FFFF`, from the emulated size register. |

Each command has its own capture and must match the entire UART byte sequence (echo, output/error and returned `msh >`). Each command is observed for roughly 450 ms of virtual time after Enter, including a 200 ms idle interval. The GPIO trace and register assertions require no extra transaction in that window and preservation of `GPIOB.CRL`, `GPIOB.ODR` and `RCC.APB2ENR`.

## Cortex-M3 Unity fixture controls

Include [`renode_aht20_control.h`](renode_aht20_control.h) only in emulated tests. The simulator's test-only MMIO range is `0x60000000–0x6000001f`; writing `RENODE_AHT20_SCENARIO` restores the requested idle sensor state and resets counters. `RENODE_AHT20_TRIGGER_COUNT` observes accepted `AC 33 00` transactions, not shell output. It increments on STOP and can also be cleared by writing 0. Read `RENODE_AHT20_ID_REG` first to check that the virtual device is mapped (`0x00414854`). The release smoke runner sets scenarios and reads counters with the same MMIO addresses using the Renode monitor.

Normal mode (`0`) serves `{24, 62, 189, 37, 207, 189, 225}` after one busy frame. Mode `1` NACKs; `2` corrupts the final CRC byte (`224`); `3` holds SCL low; `4` stays busy after trigger; `5` is uncalibrated. The header documents the other modes and counts. The production command still drives the regular STM32F103 `RCC` and `GPIOB` registers; only the test harness uses the fixture control address from firmware.

Run the separate Unity-enabled ELF through USART1 MSH:

```sh
python3 -B tests/renode/run_unity.py --elf aht20-one-shot/renode-unity/rtthread-blue-pill-aht20-unity-renode.elf --out aht20-one-shot/renode/another-unity-run --command aht20_unity --tests 7
```

The verified run produced `7 Tests 0 Failures 0 Ignored`, `OK`, and the returned `msh >`. Unity ran on the emulated Cortex-M3; the runner only validates the returned transcript. See the raw [`unity.uart`](../../aht20-one-shot/renode/unity-20261130-verified/unity.uart), [`summary.json`](../../aht20-one-shot/renode/unity-20261130-verified/summary.json), [`monitor.log`](../../aht20-one-shot/renode/unity-20261130-verified/monitor.log), and generated [`run.resc`](../../aht20-one-shot/renode/unity-20261130-verified/run.resc).

## Simulation scope

- [`blue-pill.repl`](blue-pill.repl) uses Renode's Cortex-M3, NVIC/SysTick and STM32 USART model; the stock F103 description is a reference, not an input or network dependency.[4] The scenario explicitly sets the flash VTOR and 64 KiB size register. Sim-only register accommodations provide RCC readiness/clock selection, peripheral bit-banding, writable FLASH latency bits, and inert AFIO/USB register/PMA storage. USB has no host and does not enumerate; the existing USART1 route is exercised instead. The nominal 20 KiB SRAM and 64 KiB flash maps are not capacity measurements on real boards.
- The C# fixtures are compiled and loaded by Renode.[3] `BluePillAht20Port.cs` models GPIOB at the register boundary, including clock gating and the floating/open-drain pin modes used by the image. `Aht20Fixture.cs` decodes START, STOP, addresses, bytes and ACKs from PB6/PB7 transitions, and responds on SDA with fixed byte vectors. `BluePillAdc.cs` implements only the ADC1 register path needed for the legacy smoke test.
- This is a digital integration test, not physical acceptance. The sensor progresses by reads, not analog conversion timing. No electrical timing, clock stretching, USB enumeration, ADC precision, or behavior past the observation windows is validated.

## Sources

[1] https://github.com/renode/renode/releases/tag/v1.17.1
[2] https://renode.readthedocs.io/en/latest/host-integration/uart.html
[3] https://renode.readthedocs.io/en/latest/advanced/writing-peripherals.html
[4] https://raw.githubusercontent.com/renode/renode/v1.17.1/platforms/cpus/stm32f103.repl
[5] https://github.com/renode/renode/releases/expanded_assets/v1.17.1
