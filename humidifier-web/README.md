# Humidifier Console — development environment

Web/Android client workspace for the humidifier controller (Blue Pill + DX32-PM1AT
BLE bridge). **Only the toolchain is set up here.** There is no BLE client yet:
`src/main.ts` is a placeholder page that prints the detected platform so the build
chain can be exercised.

The current device-side shell contract is [BLE-AUTH.md](../BLE-AUTH.md)
(BPM1 v1 PSK authentication and authenticated data frames). See
[BLE-INTEROP.md](../BLE-INTEROP.md) for the `@AIR` v2 telemetry schema; its
raw-shell arm/claim instructions describe historical firmware only.

## Layout

```
humidifier-web/
├── index.html            placeholder page loaded by Vite and Capacitor
├── src/main.ts           placeholder: platform / Web Bluetooth detection
├── vite.config.ts        Vite 8 + Vitest config, base './' for the WebView
├── capacitor.config.ts   appId com.eirawalker.humidifier, webDir dist
├── tsconfig.json         strict TypeScript, no emit (Vite does the transpile)
├── android/              generated Capacitor 8 Android project (commit it)
├── tests/                (empty) Vitest picks up tests/**/*.test.ts
└── package.json          pinned versions, scripts
```

## Installed versions (exact, no ranges)

| Package | Version |
| --- | --- |
| `@xterm/xterm` | 6.0.0 |
| `@xterm/addon-fit` | 0.11.0 |
| `@capacitor/core` | 8.6.3 |
| `@capacitor/android` | 8.6.3 |
| `@capacitor-community/bluetooth-le` | 8.3.0 |
| `@capacitor/cli` (dev) | 8.6.3 |
| `vite` (dev) | 8.4.1 |
| `typescript` (dev) | 5.9.3 |
| `vitest` (dev) | 5.1.2 |
| `@types/web-bluetooth` (dev) | 0.0.22 |

Capacitor 9.x is the current latest; this workspace stays on 8.6.3 as requested,
and `@capacitor-community/bluetooth-le` 8.3.0 declares `@capacitor/core >= 8.0.0`.

## Commands

```bash
npm ci                 # restore exact dependencies from package-lock.json
npm run dev            # Vite dev server on http://localhost:5173
npm run build          # tsc --noEmit, then vite build into dist/
npm test               # Vitest (no test files yet, exits 0)
npm run cap:sync       # build, then copy dist/ and plugins into android/
npm run cap:open       # open the Android project in Android Studio
npm run cap:run        # build and install on a connected device
```

## BLE contract the client must implement later

[BPM1 v1](../BLE-AUTH.md) is the normative specification for the current
firmware. The following describes planned client requirements, not features
implemented by this development-environment scaffold.

- Service `0000ffe0-0000-1000-8000-00805f9b34fb`; central writes to
  `0000ffe1-0000-1000-8000-00805f9b34fb` and subscribes to notifications from
  `0000ffe2-0000-1000-8000-00805f9b34fb`. Both characteristics carry byte
  streams, not records. Select the intended device and verify its authenticated
  identity; a shared service UUID is not a device identity.
- Provision a unique 32-byte PSK using the trusted local USB CDC or UART1
  console (`ble key set`, then the hidden prompt), and enable remote MSH with
  `ble msh enable`. Never send the PSK itself over BLE or place it in source,
  build assets, URLs or logs. The old `ble msh on` / `0x1D` (Ctrl+]) arm/claim
  mechanism is obsolete and must not be implemented.
- Subscribe to FFE2 before sending HELLO. Complete the BPM1
  HELLO → CHALLENGE → PROOF → DONE handshake, verify the server proof and DONE,
  check the expected authenticated 12-byte UID when bound to a device, and
  derive separate C2S and S2C keys using HKDF-SHA256 as specified in
  BLE-AUTH.md. Wait for the authenticated native MSH prompt before sending
  commands. GATT connection alone does not grant Shell access.
- Shell input/output must use BPM1 DATA frames (`0x10` C2S, `0x11` S2C),
  with exact per-direction sequence numbers and a 16-byte truncated HMAC-SHA256
  tag. Validate complete frames (header, length, direction, state, sequence and
  tag) before delivering payloads to the terminal. Payloads are 1–64 bytes;
  complete frames are at most 93 bytes. BPM1 authenticates traffic but does
  not encrypt it. Use the reference Python client and existing protocol test
  vectors for interoperability checks, not as an additional runtime dependency.
- FFE2 may also carry independent, unauthenticated `@AIR ` v2 JSON telemetry.
  Demultiplex only at record boundaries: consume an entire binary BPM1 packet
  by its declared length or a bounded LF-terminated telemetry line. Records
  can be fragmented or coalesced across notifications, but their bytes do not
  interleave. Never scan inside binary payloads or tags for telemetry markers;
  telemetry must not be treated as authenticated Shell output.
- Serialize and pace GATT writes; use conservative 20-byte chunks unless a
  larger safe size is established. The module UART has no flow control. Clear
  partial frames, pending writes and session keys when the connection ends;
  isolate callbacks from obsolete connection generations.
- The firmware owns the authenticated session inactivity policy. Do not add
  a separate five-minute client inactivity timer. Retain bounded connection,
  write and handshake deadlines. This branch's BLE-AUTH.md still documents
  RX-only idle expiry; the bidirectional firmware timeout change must be
  integrated separately before relying on long-running TX-only `air watch`.
  Session revocation may leave GATT connected: do not equate link state with
  authorization. No authenticated CLOSE control frame is specified in BPM1 v1;
  future session-close notifications and software UID provisioning are separate
  work (issues [#1](https://github.com/EiraWalker/rtthread-f103-blue-pill/issues/1) and
  [#2](https://github.com/EiraWalker/rtthread-f103-blue-pill/issues/2)).

Web Bluetooth works in desktop Chrome/Edge and Android Chrome over HTTPS or
localhost; it cannot filter by MAC address, so the device chooser lists nearby
devices. iOS/Safari has no Web Bluetooth — the native path uses
`@capacitor-community/bluetooth-le`.

## Android toolchain status on this machine

Verified with real runs, not assumed:

- Node 22.17.1 and npm 11.11.0: OK (`vite build`, `cap add/sync` succeed).
- JDK: only `D:\jdk` (Microsoft OpenJDK **25.0.2**) is installed.
  `gradlew --version` starts, but `gradlew assembleDebug` fails with
  `Unsupported class file major version 69` — Gradle 8.14.3 / AGP 8.13 cannot
  compile with Java 25. **Install JDK 21** and point `JAVA_HOME` at it.
- Android SDK: not installed (`ANDROID_HOME`/`ANDROID_SDK_ROOT` unset,
  `%LOCALAPPDATA%\Android\Sdk` absent). The project needs platform 36 and
  build-tools 36 (`compileSdkVersion = 36`, `targetSdkVersion = 36`, minSdk 24).
- No APK has been built or installed yet, so nothing here is device-verified.

Suggested install once approved:

```powershell
winget install --id Microsoft.OpenJDK.21 -e
# then, with command-line tools in place:
sdkmanager "platform-tools" "platforms;android-36" "build-tools;36.0.0"
```

## Notes

- `android/` is generated by `npx cap add android` and is meant to be committed;
  build outputs (`android/**/build`, `.gradle`, `local.properties`) are ignored.
- The BLE plugin declares `BLUETOOTH_SCAN`/`BLUETOOTH_CONNECT` (API 31+) and the
  legacy location/Bluetooth permissions in its own manifest, so they merge
  automatically. Add `neverForLocation` only if the app never derives location.
- `@capacitor-community/bluetooth-le` 8.x uses options-object plugin calls but the
  `BleClient` wrapper keeps positional arguments, e.g.
  `BleClient.startNotifications(deviceId, service, characteristic, cb)`.
