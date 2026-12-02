# Renode: `air`

Run from the project root on Windows. These runs load the unchanged ARM ELF in the existing Blue Pill Renode machine. They do not use the physical board, ST-Link, USB, COM ports or network listeners. The default executable is the workspace's portable Renode 1.17.1 (`--renode` can select another copy of that version).

## Automated release check

```sh
python tests/renode-air/run.py --elf PATH --expect-sha256 HASH
```

Use the exact verified Standard candidate path and digest until promotion. Without `--elf` the runner uses `air/rtthread-blue-pill-air.elf`, which may still hold the prior Nano image. `--out NEW_DIRECTORY` places the logs; otherwise the runner creates a fresh directory under `tests/renode-air/out/`. Existing directories are never overwritten. The runner prints the evidence path and exits nonzero on failure.

The 30 checkpoints retain boot, rated dashboards, `air sensor`, all 19 classification bands and the `Unavailable` legend, both help views, retirement of the three direct sensor commands and four `air --…` spellings, invalid arguments, and watch timing/cancellation. Added cases check the live `list device` table (two Sensor Devices, `swi2c1`, `uart1`, `uart2`, and `pin`; no CDC device) and SC8 resynchronization, truncated replies, and bad CRC. Each measurement asserts the actual USART2 bytes and PA2/PA3 9600 8N1 configuration, and the PB6/PB7 open-drain transactions, including receive ACKs and last-byte NACK. Non-measurement commands must leave both sensors idle.

For a newly built non-BLE ELF with the periodic environment service, pass `--background-sampling --elf ELF --expect-sha256 SHA256`. The 31-checkpoint gate distinguishes scheduled sensor traffic from command-triggered traffic and verifies that `air watch` renders the cached first sample without requesting a new one. The historical image checked into `air/` does not use this option.

To reproduce RED against the prior Nano dashboard ELF, export a copy. The first command assumes `tests/renode-air/out/previous-nano.elf` does not exist yet:

```sh
python -c "import subprocess; from pathlib import Path; out=Path('tests/renode-air/out'); out.mkdir(exist_ok=True); (out/'previous-nano.elf').open('xb').write(subprocess.check_output(['git', 'show', 'dc1b25035238a13b666fb0091b33684f2cb5a56e:air/rtthread-blue-pill-air.elf']))"
python tests/renode-air/run.py --elf tests/renode-air/out/previous-nano.elf --expect-sha256 8f75d4b1470855e832e7349ff01bd8dd885c99037ea2b2f00336b676562847fe
```

Expected: exit `1`. `device-registration.uart` shows Nano's `list` usage instead of the initialized device table. `summary.json` records the verdict, hashes and (on success) every checkpoint. Raw logs and UART captures remain on disk on failure. The platform keeps physical Flash at 64 KiB. The only exceptions to unmapped-access and unhandled-register checks are ELF-derived pre-boot RAM zero-fill padding and the exact stock UART model diagnostic for HAL clearing TC. Other warnings (e.g. model priority rounding) remain visible in the raw log.

### Watch-to-FinSH handoff

```sh
python tests/renode-air/check_handoff.py initial --out tests/renode-air/out/handoff-initial-recheck
python tests/renode-air/check_handoff.py final --elf PATH --expect-sha256 HASH --out tests/renode-air/out/handoff-final-recheck
```

Use fresh output directories. The historical `initial` image uses `air --watch` and `air --help`; exit `1` means the expected stuck watch was reproduced. Without the explicit `--elf` and `--expect-sha256` pair, `final` requires a promoted Standard ELF pinned by `air/image-verification.json`. Exit `0` means the watch relinquished input, stopped sampling, and FinSH accepted `air help`. The harness injects the guest RAM handoff flag and checks USART1; it does not emulate USB CDC.

For a newly built non-BLE ELF, also pass `--background-sampling` to `check_handoff.py final`. The watch relinquishes input while the independent sampler continues silently. Use `--nm TOOLCHAIN/bin/arm-none-eabi-nm.exe` when the toolchain is external to the checkout.

## Interactive Windows session

```sh
python tests/renode-air/run.py --interactive --elf PATH --expect-sha256 HASH
```

At the **Renode Monitor** prompt, connect directly to the virtual USART1:

```text
uart_connect sysbus.usart1
```

Interactive mode hides Renode warnings and keeps ERROR logs visible; it does not filter MSH output. To restore warnings for debugging, exit the UART connection with two Esc presses and enter `logLevel 2` at the Monitor. Automated acceptance retains its original log level and raw warnings.

Press Enter if you connected after the initial `msh >` prompt. Run `air`, `air sensor`, `air classify`, `air help` or `air watch` directly through MSH. The firmware handles echo and command editing; the built-in UART connection is the only display path in the Monitor terminal. To stop watch, send the Ctrl+C byte (`0x03`) to the guest. If the terminal intercepts Ctrl+C, press Escape twice to leave the UART connection, run `sysbus.usart1 WriteChar 0x03` in the Monitor, and reconnect. Press Escape twice to return to the Monitor and enter `quit` to exit and flush `interactive.uart`. Add `--live-uart` only if you also want a separate USART1 analyzer window.

### Repeating fixtures

Start a fresh session with `--interactive --fixture NAME` (or stop watch and quit before relaunching). The fixtures are stable across `air` and `air watch` queries; they are not one-shot responses. The SC8 peer answers only the exact read request. No data ever leaves the emulator.

| `NAME` | AHT20 | SC8 |
|---|---|---|
| `ready` (default) | 22.64 C, 24.51 %RH | 522 ppm |
| `bad-crc` | CRC mismatch | 522 ppm |
| `cold` | -12.50 C, 75.00 %RH | 522 ppm |
| `co2-silent` | 22.64 C, 24.51 %RH | No reply / timeout |
| `co2-outside` | 22.64 C, 24.51 %RH | 6000 ppm, outside module spec |
| `co2-resync` | 22.64 C, 24.51 %RH | Active frame followed by a valid 522 ppm query reply |
| `co2-truncated` | 22.64 C, 24.51 %RH | Incomplete query reply / timeout |
| `co2-bad-crc` | 22.64 C, 24.51 %RH | Complete reply with bad CRC |

This verifies MSH and the emulated GPIO/UART paths, not physical sensor accuracy, electrical timing or USB CDC. The older test entry points retain their historical commands and share the same GPIO and SC8 models.
