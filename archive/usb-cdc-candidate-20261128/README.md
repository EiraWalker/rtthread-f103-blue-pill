# RT-Thread Nano Blue Pill native USB CDC candidate

Static image acceptance passed. **No hardware was contacted or flashed.** This is a separate candidate; the three original binaries and original RT-Thread working tree were left unchanged.

| Item | Verified value |
| --- | --- |
| Raw Flash image | `rtthread-v5.3.0-nano-msh-blue-pill-usb-cdc-candidate.bin` |
| SHA-256 | `6d0af081ca5a6cb17cf6be5f3244dfe57c4642ebeeafb4527c80e8488feb5ea9` |
| Flash range | `0x08000000` through `0x0800BC23`, inclusive; 48,164 of 65,536 bytes |
| SRAM | 9,040 of 20,480 bytes statically allocated (including system and USB worker stacks); 11,440 bytes remain for the heap and its runtime allocations, including main/MSH threads. Peak usage not measured. |
| USB identity | `1209:0002`, `Local Lab`, `RT-Thread Nano Blue Pill CDC`, no serial string. This [pid.codes private-test pair](https://pid.codes/1209/0002/) is not globally unique. Never use it outside private testing or on distributed devices. No conflicting use was found in the local operations records searched. |

## What is in the image

RT-Thread v5.3.0 Nano, FinSH/MSH, existing PC13 LED app, and USART1 RX IRQ are retained; `RT_USING_DEVICE` and RT-Thread's legacy USB stack are not enabled. TinyUSB 0.20.0 is linked device-only, USB full speed, with one CDC ACM function. The endpoint addresses are `0x81` interrupt notifications, `0x02` bulk OUT, `0x82` bulk IN. The board config supplies 8 MHz HSE × 9 PLL ÷ 1.5 USB = 48 MHz; the worker checks the HAL-derived clock before powering USB. PA12 is held low as GPIO for 25 ms before enabling FSDEV and released to floating input when TinyUSB connects. The USB vectors are strong handlers bound to STM32 FSDEV. Startup retains CRT init/fini and an ABI-aligned initial MSP. No programming, erase, OTP or option-byte code was introduced.

The single shell uses USB while the terminal asserts DTR. Otherwise USART1 on PA9/PA10 at 3.3 V, 115200 8N1 is the fallback. Opening/closing USB ownership discards queued input from the prior transport and redraws the shell prompt; boot logs before DTR still go to UART. USB baud settings do not change the USB transport or fallback UART baud. USB writes are nonblocking: if a host stops reading long enough to fill the queues, output can truncate, with a notice when space becomes available. This is an unauthenticated local console, not a production configuration.

## Build and evidence

- Source: candidate worktree `E:/AI-Agent/Hermes/ops/rtthread-f103-blue-pill/workspace/rt-thread-usb-cdc-candidate`, pinned to `99428a1e7f7447955aa860f7c969273a12095b8f`. Apply `usb-cdc-full-from-rtthread-v5.3.0.patch` to that clean upstream revision to recreate the source changes (includes the prior Nano/UART/CRT setup). Apply and reverse patch checks passed. `usb-cdc-build-inputs.json` carries exact source, patch, dependency, baseline and output hashes.
- Install the three repositories listed in the input manifest under BSP `packages/`, using the manifest names and revisions; copy the bundled `packages.Kconfig` and `packages.SConscript` to `packages/Kconfig` and `packages/SConscript`. Set `TINYUSB_ROOT` to a Git checkout of upstream 0.20.0 (`3af1bec1a9161ee8dec29487831f7ac7ade9e189`); SCons rejects a different HEAD. The build itself does not download or commit code. `TINYUSB_ROOT` should be an absolute path.
- From `bsp/stm32/stm32f103-blue-pill`, set `RTT_EXEC_PATH` to the Arm GNU 14.3.Rel1 `bin` directory and `SOURCE_DATE_EPOCH=1789034083`; run `python -m SCons -j 8` using the existing Python 3.12 / SCons 4.11.1 environment. `usb-cdc-build.log` records the successful build. `usb-cdc-rebuild.log` records a second independent clean rebuild in the same worktree with byte-identical BIN and ELF.
- `usb-cdc-static-red-final.log`: the unchanged UART image passes boot, MSH, UART and memory checks but fails the USB descriptor, IRQ and transport checks as expected. `usb-cdc-session-red.log` captures the earlier USB candidate failing the added FinSH handoff linkage test. `usb-cdc-static-green.log` verifies those checks against the final bundled ELF/BIN and config. `usb-cdc-kconfig.log` verifies incompatible clock tick and worker priority settings are rejected.

The original bundle's build-input manifest, ELF, BIN, map and logs are local historical records, not included here. With the original ELF and BIN copied to a separate working directory along with the tracked verifier and configuration, set `tools` to the Arm GNU `bin` directory and run in Git Bash:

```sh
b=rtthread-v5.3.0-nano-msh-blue-pill-usb-cdc-candidate
python verify_usb_cdc_candidate.py --tools "$tools" --elf "$b.elf" --bin "$b.bin" --config usb-cdc-rtconfig.h
```

## Hardware gates still open

After an authorized flash and byte verification, boot normally with BOOT0 low and a known data-capable Micro-USB cable. Test Windows enumeration as `VID_1209&PID_0002` and a working COM port, then open the port with DTR enabled, check `msh >`, and send `help` as a single line. Repeat on Android USB host/OTG with a CDC ACM-compatible app and DTR enabled. A prompt without a command reply is not end-to-end acceptance. Reconnect and re-test. Blue Pill USB clones sometimes have incorrect D+ pull-up hardware; this firmware does not change the board's pull-up or provide VBUS sensing. Neither physical pull-up, enumeration, suspend/resume, nor runtime command replies were verified in this task.
