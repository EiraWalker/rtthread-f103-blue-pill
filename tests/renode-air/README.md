# Renode: `air`

Run from the project root on Windows. These runs load the unchanged ARM ELF in the existing Blue Pill Renode machine. They do not use the physical board, ST-Link, USB, COM ports or network listeners. The default executable is the workspace's portable Renode 1.17.1 (`--renode` can select another copy of that version).

## Automated release check

```sh
python tests/renode-air/run.py
```

The default image is `air/rtthread-blue-pill-air.elf`. Use `--elf PATH` to select a different image, `--expect-sha256 HASH` to pin it, or `--out NEW_DIRECTORY` to place the logs. The default creates a fresh directory under `tests/renode-air/out/`. Existing directories are never overwritten. The runner prints the evidence path and exits nonzero on failure.

The 26 checkpoints cover boot, the rated dashboard, the `air sensor` table (normal, negative temperature and partial read), all 19 classification bands and the separate `Unavailable` legend, both help views, retirement of `aht20`, `aht20_hw` and `sc8`, all four retired `air --…` spellings, an unknown subcommand, and an extra argument. The dashboard is checked for 56-column rules and aligned rows, byte-exact xterm foreground colors and resets, a negative temperature, and independent AHT20 CRC and SC8 timeout failures. A CRC-valid 6000 ppm is shown and rated `Severe` with a separate out-of-spec note. `air watch` shows a dashboard at `00:00:00` and `00:00:05`, must not sample early, and must return to `msh >` after raw `0x03` and stay silent afterward. The AHT20 GPIO trace and SC8 USART2 requests/replies also enforce which commands sample and which leave both sensors idle. `aht20_hw` must be absent from `help` and return `command not found` without sensor traffic.

To reproduce RED against the committed pre-dashboard `air` ELF without overwriting the current ELF, export a copy. The first command assumes `tests/renode-air/out/pre-dashboard.elf` does not exist yet:

```sh
python -c "import subprocess; from pathlib import Path; out=Path('tests/renode-air/out'); out.mkdir(exist_ok=True); (out/'pre-dashboard.elf').open('xb').write(subprocess.check_output(['git', 'show', '6cd850bf3251ab95afa314c516d84c7c871411b8:air/rtthread-blue-pill-air.elf']))"
python tests/renode-air/run.py --elf tests/renode-air/out/pre-dashboard.elf --expect-sha256 65a45fddb93469bf94944c77a0819d1e580706cd4020ba8ea34b6dc8de881633
```

Expected: exit `1`, with the old three uncolored measurement lines instead of the dashboard in `air-default.uart`. `summary.json` records the verdict, hashes and (on success) the checkpoints. Raw logs and UART captures remain on disk on failure. Renode 1.17.1 can attempt to zero-fill a RAM segment at its Flash load address. The gate verifies the ELF's file-backed bytes fit in 64 KiB of Flash and the runtime segment fits in SRAM, then permits only the exact ELF-derived zero-fill warning before boot. It does not map extra Flash or ignore runtime out-of-range access.

### Watch-to-FinSH handoff

```sh
python tests/renode-air/check_handoff.py initial --out air/handoff-initial-recheck
python tests/renode-air/check_handoff.py final --out air/handoff-final-recheck
```

Use fresh output directories. The historical `initial` image uses `air --watch` and `air --help`; exit `1` means the expected stuck watch was reproduced. The `final` run pins the current ELF to `air/image-verification.json` and uses `air watch` and `air help`; exit `0` means it recovered. The harness injects the guest RAM handoff flag through Renode and checks USART1; it does not emulate USB CDC.

## Interactive Windows session

```sh
python tests/renode-air/run.py --interactive
```

At the **Renode Monitor** prompt, connect directly to the virtual USART1:

```text
uart_connect sysbus.usart1
```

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

This verifies MSH and the emulated GPIO/UART paths, not physical sensor accuracy, electrical timing or USB CDC. The existing tests in `tests/renode-sc8/` and `tests/renode/` remain unchanged.
