# Renode: `air`

Run from the project root on Windows. These runs load the unchanged ARM ELF in the existing Blue Pill Renode machine. They do not use the physical board, ST-Link, USB, COM ports or network listeners. The default executable is the workspace's portable Renode 1.17.1 (`--renode` can select another copy of that version).

## Automated release check

```sh
python tests/renode-air/run.py
```

The default image is `air/rtthread-blue-pill-air.elf`. Use `--elf PATH` to select a different image, `--expect-sha256 HASH` to pin it, or `--out NEW_DIRECTORY` to place the logs. The default creates a fresh directory under `tests/renode-air/out/`. Existing directories are never overwritten. The runner prints the evidence path and exits nonzero on failure.

The 16 checkpoints cover boot, rated and raw sampling, all 19 classification rows, both help views, removal of the old `aht20` and `sc8` commands, CRC failure with good CO₂, silent SC8 with good temperature/humidity, the out-of-spec warning, and watch at `00:00:00` and `00:00:05`. Watch must not sample early, must return to `msh >` after raw `0x03`, and must stay silent afterward. Checks also read back the GPIO AHT20 trace and SC8 USART2 requests/replies independently of the printed measurements. `aht20_hw` is checked for registration, not executed.

To reproduce RED on the frozen former release:

```sh
python tests/renode-air/run.py --elf sc8-aht20/rtthread-blue-pill-st-cdc-sc8-aht20.elf --expect-sha256 4038ffa52a2a2689a5100d1a8f802968916d1edf6db6e9ba81eaab7e44b1d3b8
```

Expected: exit `1`, with `air: command not found.` in `air-default.uart`. `summary.json` records the verdict, hashes and (on success) the checkpoints. Raw logs and UART captures remain on disk on failure. Renode 1.17.1 can attempt to zero-fill a RAM segment at its Flash load address. The gate verifies the ELF's file-backed bytes fit in 64 KiB of Flash and the runtime segment fits in SRAM, then permits only the exact ELF-derived zero-fill warning before boot. It does not map extra Flash or ignore runtime out-of-range access.

## Interactive Windows session

```sh
python tests/renode-air/run.py --interactive
```

The launch opens the **USART1 analyzer** for the readable board console. Once `msh >` is visible there, **enter the following in the Renode Monitor in the original terminal**, not into the analyzer. `air_send` paces bytes into the firmware UART; it does not invoke a host implementation or call directly into the firmware. Run these one line at a time:

```text
 air_send "air"
 air_send "air --sensor"
 air_send "air --classify"
 air_send "air --help"
 air_send "air --watch"
```

The watch prints immediately and repeats every five virtual seconds. Type `air_stop` in the Monitor to send a single Ctrl+C (`0x03`) to the virtual board, leaving Renode running. Verify `air: watch stopped` and `msh >` in the analyzer. `quit` in the Monitor exits and releases the raw `interactive.uart` capture. The Monitor commands are the tested input path, and avoid GUI paste/unpaced UART input or Windows intercepting Ctrl+C as a host interrupt.

### Repeating fixtures

Start a fresh session with `--interactive --fixture NAME` (or stop watch and quit before relaunching). The fixtures are stable across `air` and `air --watch` queries; they are not one-shot responses. The SC8 peer answers only the exact read request. No data ever leaves the emulator.

| `NAME` | AHT20 | SC8 |
|---|---|---|
| `ready` (default) | 22.64 C, 24.51 %RH | 522 ppm |
| `bad-crc` | CRC mismatch | 522 ppm |
| `cold` | -12.50 C, 75.00 %RH | 522 ppm |
| `co2-silent` | 22.64 C, 24.51 %RH | No reply / timeout |
| `co2-outside` | 22.64 C, 24.51 %RH | 6000 ppm, outside module spec |

This verifies MSH and the emulated GPIO/UART paths, not physical sensor accuracy, electrical timing or USB CDC. The existing tests in `tests/renode-sc8/` and `tests/renode/` remain unchanged.
