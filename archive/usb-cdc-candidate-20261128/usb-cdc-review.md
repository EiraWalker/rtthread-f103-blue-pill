# Static source review and disposition

The two independent, read-only reviews inspected the preliminary patch `8bc8d5fe193c4b3c561bee43896f61f1cb9511b48542ac0369c8f49f5c6f8172` with input manifest `8e4d028d48326680ce75abd28b32271752fbe9d5f3112f0c1cd143fd4ba27a6e`. Both confirmed those inputs; the preliminary image is superseded. Nothing in either review was a hardware test. Final manifest: `47d72cadd8b84d703a62f56de79c57736987a15f5763c21b96f3ae6708d4e81f`.

## Standards

1. UART input could replay when USB disconnected while MSH was busy. The worker now clears both transport RX queues under the same interrupt lock as the ownership change; the shell consumes a handoff before reading the new route.
2. Kconfig admitted a tick rate and shell priority unsupported by the worker. The final build restricts the option to a 1 kHz tick and positive FinSH priority; `usb-cdc-kconfig.log` contains the negative probes. AUTH is excluded because this is a single local shell, not a per-connection authentication design.
3. The build path accepted an arbitrary TinyUSB HEAD. SCons now requires TinyUSB 0.20.0's exact Git commit; the bundle README records dependency setup.
4. New C/header files lacked the repository's prescribed header metadata and guards. The files now follow that layout.

## Spec

1. A valid USB port appeared silent without DTR and the initial prompt had gone to UART. DTR is required and documented; FinSH now redraws the prompt on handoff.
2. A partial line survived transport changes. FinSH now resets the partial line and escape state before consuming bytes from the new transport. `usb-cdc-session-red.log` and the final green log distinguish the missing and linked handoff paths. The effects still need a device-side test.
3. USB output could silently truncate under backpressure. The bounded queue was enlarged to 2 KiB and deferred truncation reporting was added. Deliberate nonblocking behavior remains; no unbounded log wait was added.
4. The upstream patch alone does not recreate ignored `packages/` build inputs. The bundle includes and hashes those two files and records the three upstream repository pins.

The final ELF/BIN, patch apply/reverse checks, manifest, repeated clean build and disassembly-based static verifier were checked after the corrections. Do not infer live USB behavior from those checks.
