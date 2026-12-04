# Blue Pill BLE MSH: PSK protocol v1

This is for the independently verified 128 KiB Blue Pill build. It replaces the 60-second arm/claim route; neither `ble msh on` nor Ctrl+] opens the shell. The retained Console Router selects only USB CDC, UART1, or the authenticated queue. An old raw-shell client must not be used with this firmware.

## Setup and ownership

1. Configure the **DX32 module's** pad 4 (`PB4`) as a status output (`AT+LED=2`, expect `OK`) over trusted local UART while BLE is disconnected. The V1.1 manual (printed pp. 10 and 37) documents factory `LED=0` as reset input and `LED=2` as **low disconnected, high connected**. Connect pad 4 to **STM32 PB4** with common ground. STM32 PB4 remains an input with a pull towards disconnected: pull-down for direct wiring, or pull-up with `BSP_DX32_LINK_ACTIVE_LOW` for a measured inverted signal. Keep UART3 PB10/PB11 and disable textual UART status notices. The DX32 GATT contract stays FFE0 service, FFE1 central writes, FFE2 notify. Firmware does not issue persistent module AT settings or drive a disconnect pulse on PB4.
2. On a trusted USB CDC or UART1 console with terminal-side local echo and logging **off**, run bare `ble key set`. If a key exists, the board asks `ble: replace existing key? (y/n)`; enter `y` to replace it or `n` to keep it. Wait for the hidden prompt before sending 64 hex digits representing a client-generated 32-byte CSPRNG key, followed by Enter. Do not put the key on the command line. The dedicated reader keeps the confirmation and key out of FinSH echo/history, does not switch transports, and wipes the decoded buffer after use. `ble msh enable|disable` persists the preference (a key is required to enable); replacing a key does not enable MSH. `ble disconnect` closes the Shell session and requests a radio disconnect. An ordinary local-console takeover still only revokes the Shell session.
3. Subscribe to FFE2, then use the handshake below. After verified `DONE`, await the authenticated native MSH prompt. Local input still takes priority. A connection edge changes the generation; the board stops accepting a stale queue immediately and its worker wipes authentication and buffered state. The IRQ only records the edge; no Flash or HMAC work is done there.

After a timeout or Ctrl+C during hidden input, press Enter on the same console before issuing another command. The firmware discards through the end of that input line, even if the remainder arrives late or the other trusted console takes over. At command admission FinSH rechecks the owner generation before adding the line to history or dispatching it.

### Wired Profile metadata

Run `ble` or `ble help` for the complete command list, including local-only restrictions. Invalid or incomplete arguments print the same help and return an invalid-argument error; operation failures retain their own error responses.

An authenticated BLE MSH session can manage the board, including `ble key status`, `ble key erase`, and `ble msh enable|disable`. Status never returns the key. Only `ble key set` (BPM1 provides no encryption) and `ble profile` (the radio is in transparent mode) require a local console. Erasing the key or disabling MSH revokes the session immediately and restores local Shell ownership without forcing the radio to disconnect. The revoked session does not receive a save acknowledgment; check the result locally. Re-enabling an already enabled MSH does not close its session.

The client starts on an explicitly selected local port. Ctrl+U (`0x15`) clears the local FinSH edit line without executing it; wait for `@PROFILE1 READY` followed by the native MSH prompt before sending a command. A boot or USB-attach prompt alone is not an acknowledgement. The normal local-console priority can revoke BLE shell ownership, but does not disconnect the radio. Ctrl+U cannot reset the protected hidden-input reader; follow its same-console resync instructions after an interrupted key write.

On the trusted USB CDC or UART1 console, `ble profile` reads the module's current Manufacturer Specific Data. It returns exactly one `@PROFILE1 MFG <value>` result line, where the value is a hex byte sequence, `none` (empty), `busy` (radio connected or link transition), or `error` (no valid reply). Hex bytes are the AD value only: two little-endian company identifier bytes followed by optional payload bytes, with no AD length or type byte. There is no mask in the advertisement. This is a wired management command, not a BPM1 frame, and returns no key material.

For an unconfigured device, an automated client uses `ble key set` and waits for the exact first-time prompt: `ble: enter 64 hex digits for initial PSK, then Enter (hidden); Ctrl+C cancels`. The older generic hidden prompt does not prove that replacement is guarded, so it must not authorize an automated write. If the board asks for replacement confirmation, the client must not send a key without explicit consent. Pairing does not enable BLE MSH automatically.

The DX32 driver sends the read-only `AT+ADVDATA` query only when PB4 indicates a disconnected radio. It exclusively owns UART3 TX and RX during the transaction; a connect edge aborts subsequent writes and invalidates the reply. An already connected peer is not forced off. The design relies on the commissioned `AT+LED=2` status signal; software cannot retract a UART byte already in flight or detect a connection before the module signals it. Close competing BLE links before pairing. See the vendor's [DX32-PM1AT 技术手册 V1.1](https://www.bluetoothdx.com/support.html), §18 and AT command 22. Custom advertisement bytes are not retained across power cycles; repeat discovery setup or use a filter that matches stable bytes. The saved data is a discovery filter, never proof of identity.

## Windows BLE client

Install Bleak with `python -m pip install bleak`, then run `python tools/bluepill_ble_shell.py --address XX:XX:XX:XX:XX:XX` with your module's BLE address. Alternatively, put just the address on one line in `tools/bluepill_ble_shell.address` (not tracked) and omit `--address`. Enter the PSK only at the hidden prompt.

The client matches the exact address, not the device name or the shared FFE0 UUID. It listens continuously for up to 60 seconds by default and connects as soon as it sees the target. Use `--scan-timeout 90` if the module takes longer to become visible after a disconnect. If another client is still connected, disconnect it first. This setting only affects discovery, not GATT connection or authentication timeouts.

The interactive client has no local session inactivity timer. The firmware controls session expiry, which need not disconnect BLE. If the Shell stops responding after genuine inactivity, exit with Ctrl+] and reconnect to authenticate again.

## Wire format

All lengths and integer fields are **big-endian**, except the UID representation described below. All sizes are bytes. The common header is `B7 | 01 | TYPE:u8 | BODY_LEN:u16`, where `BODY_LEN` includes the tag if present. Accepted packet size is at most **93 bytes**. GATT/serial reads and notifications can split packets at any offset; buffer exact lengths. There are no text separators inside binary MSH packets.

| TYPE | Direction | Body (bytes) | BODY_LEN |
|---|---|---|---:|
| `01` HELLO | C→S | `Nc[16]` | 16 |
| `02` CHALLENGE | S→C | `UID[12] || Ns[16] || Rs[32]` | 60 |
| `03` PROOF | C→S | `Rc[32]` | 32 |
| `04` DONE | S→C | `Finish[32]` | 32 |
| `10` DATA | C→S | `SEQ:u64 || Payload[1..64] || Tag[16]` | 25–88 |
| `11` DATA | S→C | `SEQ:u64 || Payload[1..64] || Tag[16]` | 25–88 |

`T = ASCII("BPM1") || 01 || UID[12] || Nc[16] || Ns[16]`. UID is the STM32 unique ID as three registers in address order, with each register serialized little-endian. A client provisioned for a specific board should verify its expected UID as well as verifying `Rs`. `Nc` is freshly generated by the client's CSPRNG. `Ns = durable_counter:u64 || SRAM_handshake_counter:u64`; the persistent component advances at boot and during durable configuration transitions. The SRAM counter starts from zero at startup and is incremented before each challenge, not reset by disconnect or key rotation.

- `Rs = HMAC-SHA256(K, ASCII("server") || T)`; `Rc = HMAC-SHA256(K, ASCII("client") || T)`. The two labels separate roles. Unlike an encoding covering only nonces, v1 authenticates the full transcript including version and UID.
- HKDF-SHA256 Extract uses `IKM=K` and `salt=Nc || Ns`. Expand to 32 bytes with `info=T || ASCII("c2s")` and separately with `info=T || ASCII("s2c")`. `Finish = HMAC-SHA256(K_s2c, ASCII("finished") || T)`.
- All handshake proofs use the full tag. Verify tags in constant time. DATA tag is the first 16 bytes of `HMAC-SHA256(K_direction, Header || SEQ || Payload)`. Each direction accepts only the exact next sequence, starting at 1, and does not wrap. Never dispatch a payload or act on its type until length, state, direction, sequence and tag pass. No key is carried on the wire.
- `@AIR` telemetry remains an **independent, unauthenticated** LF-terminated line (existing v2 schema). It is allowed when telemetry is enabled and PB4 reports connected, even without MSH authentication. FFE2 clients demultiplex at **record boundaries**: if the next byte is `B7`, consume a complete binary packet by length before looking for another record; if it starts `@AIR `, consume a bounded line. Never interpret binary payload or tag bytes as telemetry. One UART TX lock prevents bytes of separate records interleaving. Telemetry is not a trustworthy command or authentication input.

```mermaid
sequenceDiagram
    participant C as BLE central
    participant S as Blue Pill
    participant M as Console Router / FinSH
    C->>S: FFE1 HELLO(Nc)
    S->>S: Read verified journal; allocate unique Ns
    S-->>C: FFE2 CHALLENGE(UID, Ns, Rs)
    C->>C: Verify Rs and expected UID; derive keys
    C->>S: FFE1 PROOF(Rc)
    S->>S: Verify Rc; derive directional keys
    S-->>C: FFE2 DONE(Finish)
    C->>C: Verify Finish
    S->>M: Publish authenticated generation; reset editor/history
    M-->>C: FFE2 authenticated DATA: native prompt
    C->>M: Validated C2S DATA via worker queue
    M-->>C: Authenticated S2C DATA via UART3
    S->>M: PB4 edge or revoke: block old generation, reclaim locally
```

```mermaid
stateDiagram-v2
    [*] --> UNAUTHENTICATED
    UNAUTHENTICATED --> WAIT_CLIENT_PROOF: Valid HELLO, persistent enable, link up
    WAIT_CLIENT_PROOF --> AUTHENTICATED: Valid PROOF and DONE sent
    UNAUTHENTICATED --> FAILED: Invalid binary header or challenge cannot be safely issued
    WAIT_CLIENT_PROOF --> FAILED: Invalid / duplicated packet or handshake deadline
    AUTHENTICATED --> FAILED: Invalid DATA, sequence, tag, frame/idle timeout or RX overflow
    FAILED --> UNAUTHENTICATED: Cooldown; fresh HELLO required
    WAIT_CLIENT_PROOF --> UNAUTHENTICATED: Link edge or local revoke; erase session material
    AUTHENTICATED --> UNAUTHENTICATED: Link edge, revocation or configuration change
```

Handshake completion deadline: 5 seconds; individual frames: 2 seconds. The authenticated Shell defaults to a 5-minute **session inactivity** timeout. A verified RX frame accepted into the Shell queue or a complete authenticated TX frame sent over UART on the live session restarts the timer. `air watch` can therefore keep the session open without client input. Queued or failed TX, incomplete RX, and independent plaintext `@AIR` telemetry do not count.

Set `BSP_DX32_SESSION_IDLE_MS` (milliseconds) in the DX32 BSP's `menuconfig`, or set `CONFIG_BSP_DX32_SESSION_IDLE_MS=<ms>` in its `.config` and regenerate the header before rebuilding. The default is `300000`; `0` disables only the session inactivity timer, not handshake/frame deadlines or revocation.

Failures throttle for 1 second, rising to 5 seconds after five consecutive failures (also across link cycling). Saturation of the software UART RX FIFO revokes the session. A record already transmitting on the same link is completed, so the next telemetry line still starts at a record boundary. Retry with a fresh HELLO after cooldown. If the UART write itself fails, both senders stop using that damaged byte stream until the BLE link reconnects. A local revoke also requires a fresh link generation. An already-admitted command is not forcibly killed; cooperative commands such as `air watch` check handoff. BLE authentication grants the normal privileged MSH, not a sandbox for untrusted users.

## Code and persistence

| Location (relative to Blue Pill BSP unless named otherwise) | Responsibility |
|---|---|
| `applications/ble_auth/auth_protocol.*`, `vendor/` | Transcript, HKDF and directional frame codec; unmodified Sweet B HMAC-SHA-256 and TinyCrypt constant-time comparison |
| `applications/ble_auth/key_store.*`, `key_store_stm32.c` | Committed Flash snapshots, persistent enable/key, monotonic counter journal, halfword HAL backend |
| `applications/ble_auth/secure_transport.*` | Frame assembly, deadlines, failure cooldown, generation-bound verified RX and aggregated TX in `bleauth` |
| `applications/ble_auth/ble_admin.c`, `local_console.h`, `board/console.c` | Local-only provisioning, hidden input, native editor reset and routing |
| `board/dx32_ble.*`, `applications/environment/telemetry_service.c` | PIN edge tracking, serialized raw UART3, telemetry link gating without MSH dependency |
| `SConstruct`, `applications/SConscript`, `board/linker_scripts/link.lds` | Build linkage and reservation of `0x0801F000–0x0801FFFF` (4 × 1 KiB), not in the ELF load image |
| `tests/ble-auth/` (repository root) | Host vectors, Flash fault model and exact guest ELF verification |

The 128 KiB option links firmware into 124 KiB and reserves the four remaining pages. Use only a board verified writable over the full range. Production updates must preserve these pages and must not mass-erase. The store uses Flash wear distribution, commit/read-back, boot-slot journaling and fail-closed recovery for ambiguous data. See [the store test notes](tests/ble-auth/store_README.md) for the modeled faults.

## Asynchronous Shell output

- FinSH enqueues raw bytes in a static 256-byte FIFO for its published generation. LF still expands to CRLF, reserving room for both bytes before enqueuing either. If the FIFO is full, FinSH waits on a separate progress semaphore without holding a mutex or IRQ mask. Revocation or an obsolete generation cancels pending output rather than re-routing it.
- `bleauth` checks link/revocation and RX before sending at most one S2C frame. If RX used its whole read budget, it checks RX again before starting TX. It takes up to 64 payload bytes when full-sized data is available, or when the oldest pending byte has waited 3 ms (3 ticks at 1 kHz). It alone encodes frames and assigns TX sequence numbers. The 3 ms is a batching threshold, not a UART completion or BLE delivery guarantee. BPM1 v1, the verified RX ring (128 B), transport limits and persistent storage are unchanged.
- A binary work semaphore is signaled on an empty-to-nonempty TX transition, a 64-byte threshold crossing, connection edges, a UART RX watermark, and session/configuration changes. A wait of at most 2 ms also catches short RX bursts, sticky overflow, and deadlines. Queue state, not a semaphore token, decides whether there is work. `guard` protects the session and configuration; it is released before data-frame UART I/O and reacquired for completion against the captured generation. The handshake still uses `guard` for one record at a time. `tx_lock` serializes entire UART records including telemetry. FinSH does not acquire either lock on its normal output path.
- With DX32 enabled, UART3 TX uses the F1 transmit interrupts. The driver holds `tx_lock`, checks the owner and epoch before submitting the first byte, and uses TC for the final byte. Revocation cancels unsent data; a started record on the same live link may finish. `ble disconnect` gives the authenticated closing message a shared 100 ms enqueue/drain budget, then revokes the old owner. The driver gates ordinary TX, waits up to 80 ms for `tx_lock`, checks that USART3 is enabled and idle, and sends the literal `AT+DSCET=1\r\n` under the same lock. It waits up to 250 ms for PB4 to indicate disconnected after the UART send (itself bounded to 40 ms). UART `OK` is not proof of disconnect. On timeout the gate is released so healthy unauthenticated telemetry can resume, but the revoked Shell does not reopen on that epoch. Neither a stale epoch nor a bad PB4 mode can start the command on a newer link.

## References

- DX32-PM1AT 蓝牙模块技术手册 V1.1 (vendor support downloads): printed pp. 10–11 and 37 for PB4 and `AT+LED`; pp. 20–21 and 26 for transparent-mode disconnect and CRLF framing. The vendor PDF is not redistributed here.
- STMicroelectronics: [STM32F103x8/xB datasheet (DS5319)](https://www.st.com/resource/en/datasheet/stm32f103c8.pdf), [STM32F10xxx Flash programming manual (PM0075)](https://www.st.com/resource/en/programming_manual/pm0075-stm32f10xxx-flash-memory-microcontrollers-stmicroelectronics.pdf).
- STMicroelectronics: [RM0008](https://www.st.com/resource/en/reference_manual/cd00171190.pdf), §27.3.2 and §27.6.1: USART TXE for refilling the data register and TC for the end of the final byte.
- [RFC 4231](https://www.rfc-editor.org/rfc/rfc4231) and [RFC 5869](https://www.rfc-editor.org/rfc/rfc5869): HMAC and HKDF known-answer tests. See the [vendoring notes](workspace/rt-thread/bsp/stm32/stm32f103-blue-pill/applications/ble_auth/vendor/README.md) for exact upstream revisions and licenses.
- The pinned RT-Thread sources define the [semaphore ceiling and ISR wakeup path](workspace/rt-thread/src/ipc.c), [Serial V1 RX indications and FIFO status](workspace/rt-thread/components/drivers/serial/dev_serial.c), and [millisecond-to-tick rounding](workspace/rt-thread/src/clock.c).

## Verification and limits

- `python tests/ble-auth/protocol_vectors.py --cc GCC` exercises the production C codec against independent Python HMAC and known answers from RFC 4231/RFC 5869. `python tests/ble-auth/store_run.py --cc GCC` runs the fault-injection store tests. No actual credentials are used.
- `python tests/ble-auth/transport_run.py --cc GCC` tests the production DX32 driver's UART/PIN boundary. It checks the exclusive AT transaction, lock and PB4 timeouts, idle UART qualification and normal TX recovery; use `--active-low` to test the reverse bias. `python tests/ble-auth/secure_tx_run.py --cc GCC` covers the production transport and codec against a deterministic RTOS/wire fake.
- For the Renode inactivity check, build a separate BLE ELF with `CONFIG_BSP_DX32_SESSION_IDLE_MS=12000` and add `--session-idle-ms 12000` to the Renode command instead of `--require-async-aggregation`. It exercises `air watch` beyond the RX-silence boundary, RX without a reply, and idle expiry despite plaintext telemetry. For an ELF configured with `0`, use `--session-idle-ms 0`; optionally pass `--session-idle-nm <arm-none-eabi-nm>` to advance the emulated RT-Thread clock through the long quiet wait.
- `python tests/ble-auth/run.py --elf ELF --expect-sha256 SHA256 --renode RENODE_EXE --out FRESH_DIR --require-async-aggregation` tests the exact ELF. A test-only peer reacts to the literal UART command and asserts PB4 in the disconnected state, or returns UART `OK` without a PB4 change to test timeout. The runner checks local and remote disconnect, exact authenticated close frames, resumed telemetry after timeout, fresh authentication after reconnect and exact 64-byte echo with fewer than 64 frames. The tested firmware coalesced that burst into one frame. Use `--pb4-active-low` with an ELF built for the inverted signal.
- Renode does not model the physical radio or real Flash timing. The host and emulator checks do not prove line-rate UART behavior, BLE/USB operation, or physical power-loss behavior. No board was flashed for these checks.
- There is **no confidentiality**. HMAC does not stop observation or a live relay. Use a unique high-entropy PSK per device. The key is plaintext in internal Flash and physical/debug access is outside this threat model. No irreversible read protection is applied. External restoration of a complete older valid image is indistinguishable without an independent monotonic trust anchor; if journal data is lost/restored, rotate to a **new** client-generated key before provisioning. There is no guarantee of secure forensic erase, peripheral buffer erasure, or zero bytes already on the wire at a disconnection edge.
- With DX32 enabled, the USART3 IRQ records sampled hardware RX errors and the driver also detects software FIFO saturation. RX loss invalidates Shell admission without corrupting telemetry framing on a functioning link. The host register fake and Renode do not reproduce all physical IRQ timing, overrun or flow-control behavior; those remain board checks.

### Cortex-M3 resource comparison (async aggregation baseline)

GNU Arm 14.3.Rel1, measured on the periodic-telemetry candidate, synchronous PSK baseline, and asynchronous transport before adding the DX32 disconnect command:

| Measure | Telemetry only | Synchronous PSK (`7a506b4`) | Asynchronous PSK |
|---|---:|---:|---:|
| Firmware Flash (`text + data`) | 67,268 B | 77,040 B | 78,892 B |
| Linked SRAM (`data + bss`) | 14,072 B | 16,624 B | 16,664 B |
| Separate credential journal | 0 B | 4,096 B | 4,096 B |

The async worker stack is 1,408 B to leave room for the SC8 driver's on-demand Serial V1 allocation. Renode exercised a successful SC8 sample and reported stack high-water marks of 32% FinSH, 53% `bleauth`, 44% telemetry and 38% sampling. These are sampled workloads, not worst-case limits.

ELF SHA-256: telemetry `3d6789eeae094652608bb0dffb2d00b7e9d773597e49d2c14c09f43db16527fe`; synchronous PSK `182d1561238b1be9a3996be1dd1474e9ed82fe72b68d0a94e1f47f217b5a197e`; asynchronous PSK `d569907d47db84cf35138800776ac7ebf7e82e1a4d5fefbbc3b4674bc71cca8e`. ELFs and captures are not added to this source release.
