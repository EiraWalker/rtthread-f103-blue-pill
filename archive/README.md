# Archived firmware and experiments

These are frozen releases, rollback images, test inputs, and historical source copies. Build the current firmware from [BUILD.md](../BUILD.md), not from sources here. Current host and emulator entry points stay in [tests/](../tests/); several load the frozen ELF/BIN files below.

| Study | Location |
| --- | --- |
| `air` release and watch handoff baseline | [air/](air/README.md) |
| AHT20 and CO₂ sensor releases | [aht20-one-shot/](aht20-one-shot/), [co2-aht20/](co2-aht20/), [sc8-aht20/](sc8-aht20/), [sc8-diagnostic/](sc8-diagnostic/) |
| Flash capacity and MCU die temperature | [flashinfo/](flashinfo/), [flashinfo-128k/](flashinfo-128k/), [temperature-one-shot/](temperature-one-shot/) |
| SRAM profile experiments | [sram-optimized/](sram-optimized/), [sram-optimized-v2/](sram-optimized-v2/) |
| USB CDC candidates and reports | [st-cdc-local-tests/](st-cdc-local-tests/), [usb-cdc-candidate-20261128/](usb-cdc-candidate-20261128/README.md), [usb-cdc-rx-session/](usb-cdc-rx-session/), [usb-cdc-serial-state/](usb-cdc-serial-state/), [usb-cdc-split-ep/](usb-cdc-split-ep/), [usb-cdc-tinyusb021-mps16/](usb-cdc-tinyusb021-mps16/) |

Old receipts, source snapshots, patches and Git object references retain the paths recorded at the time. Some old scripts require the original BSP, test models or toolchain; use the entry points in `tests/` for current regression checks. Local deployment records, logs, raw captures, and missing historical binaries are not included. Send new test output to a fresh `--out` directory outside the archive when the runner supports it.
