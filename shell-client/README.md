# Blue Pill Shell

One TypeScript/xterm.js client for Web and Android. It starts in `local />` without hardware, connects to the Blue Pill over authenticated BPM1 BLE, or opens USB CDC and USB-UART as raw serial streams. The Python client remains a protocol reference and fallback.

Web and Android share the dark [Campbell palette from Windows Terminal](https://learn.microsoft.com/en-us/windows/terminal/customize-settings/color-schemes), including all 16 ANSI colors. The terminal prefers the locally installed `Maple Mono Normal NF CN`; where unavailable, it uses the next installed monospace font without downloading one. Android's launch screen and system bars use the same dark background.

The current device-side shell contract is [BLE-AUTH.md](../BLE-AUTH.md)
(BPM1, version 1 of Blue Pill Messaging Protocol: PSK authentication and authenticated data frames). See
[BLE-INTEROP.md](../BLE-INTEROP.md) for the `@AIR` v2 telemetry schema; its
raw-shell arm/claim instructions describe historical firmware only.

## Layout

```
shell-client/
├── index.html            same page loaded by Vite and Capacitor
├── src/                  local shell, routing, protocol, transport and vault
├── vite.config.ts        Vite 8 + Vitest config, base './' for the WebView
├── capacitor.config.ts   appId com.eirawalker.shell, webDir dist
├── tsconfig.json         strict TypeScript, no emit (Vite does the transpile)
├── android/              generated Capacitor 8 Android project (commit it)
├── tests/                Vitest protocol, transport, credentials and shell tests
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

Android USB uses `@leeskies/capacitor-usb-serial@0.2.0` (Capacitor 8 peer range) and the pinned `usb-serial-for-android` 3.10.0 driver from JitPack. Both are MIT-licensed; their notices are included in the Web build and APK. `npm ci` applies a version-checked patch to the native bridge so that closing an idle reader cannot invalidate a newly opened port. It does not replace either USB driver. If using `npm ci --ignore-scripts`, apply the bridge patch explicitly with `npm run postinstall` before building Android.

## Commands

```bash
npm ci                 # restore exact dependencies from package-lock.json
npm run dev            # Vite dev server on http://localhost:5173
npm run build          # tsc --noEmit, then vite build into dist/
npm test               # offline Vitest tests
npm run cap:sync       # build, then copy dist/ and plugins into android/
npm run cap:open       # open the Android project in Android Studio
npm run cap:run        # build and install on a connected device
```
Use Chrome/Edge on HTTPS or localhost for Web Bluetooth, Web Serial and Web Crypto. The browser device chooser requires a user gesture; use the toolbar if Enter does not open it. Android uses native plugins rather than browser hardware APIs. There is no backend.

## Usage

- Type `help`, `help key`, `help connect`, `status`, `devices` or `clear`. Tab completes commands; arrow keys edit the line or recall command names without arguments.
- **Credentials:** `key generate [name]`, `key import [name]`, `key list`, `key export [name]`, `key replace [name]`, `key delete [name]`. Import the board's existing 32-byte PSK once in the masked dialog, not as a command argument. There is no separate password. Export requires explicit confirmation and uses a temporary dialog outside terminal history. Provision newly generated keys manually on the board's trusted console; generating a key does not change the board.
- **BLE:** Run `connect ble` or click **Connect BLE**, choose a saved credential, then choose the DX32 in the system picker. Only authenticated output is displayed and input is enabled after the native MSH prompt. BPM1 does not encrypt traffic. `@AIR` records are isolated and discarded. A bound UID must match the authenticated board. For boards that report all zeros, leave the binding blank: a valid PSK still works, with a warning that the UID is not unique. The firmware controls session inactivity. If it revokes the session without dropping BLE, return to local and reconnect.
- **Serial:** Run `connect serial` or click **Connect Serial**. Choose a browser port or an attached Android OTG device and approve OS access. The default is 115200, 8N1, no flow control, DTR/RTS off. Some OS/adapter combinations may pulse lines when opening; do not wire them to reset while testing. Unsupported flow-control/line settings are rejected. Press Enter for the board prompt if necessary.
- **Return to local:** Ctrl+] or **Return to local** closes the physical link without sending Ctrl+] to the device. Detach or link errors also return to `local />`. The touch toolbar offers Ctrl+C, Tab, Esc and arrows.

IndexedDB stores AES-256-GCM ciphertext, authenticated name/UID metadata and a non-extractable Web Crypto wrapping key for each record. The same browser origin or Android app can decrypt automatically. This avoids storing plaintext PSK bytes, but it does not protect against malicious code in that origin/app or compromise of its local profile. The Web origin and Android app store credentials separately. Temporary byte buffers are cleared on a best-effort basis; JavaScript cannot guarantee memory erasure.

The previous password-encrypted database is left untouched. It cannot be opened by this version. Re-import the board's existing PSK and its previous UID binding, if any, or recover the PSK in the previous client with its original password before re-importing. No board-side key change is required.

On Web Bluetooth, transient GATT setup failures before notification subscription are retried within one connection deadline, on the device already selected. Authentication failures are not retried. If the board does not appear in the picker, wait for it to advertise and close any other BLE client before selecting it again.

## Android build and acceptance

Set `JAVA_HOME` to JDK 21 and `ANDROID_HOME` to an SDK with platform 36 and Build Tools 36.0.0. The Gradle project pins those Build Tools for the app and native plugins. From this directory on Windows:

```powershell
npm run cap:sync
.\android\gradlew.bat -p android :app:assembleDebug
```

The debug artifact is `android/app/build/outputs/apk/debug/app-debug.apk`. To run the USB bridge lifecycle tests with fake Android USB devices:

```powershell
.\android\gradlew.bat -p android -I "$PWD/tests/android-usb-serial/usb-serial-tests.init.gradle" :leeskies-capacitor-usb-serial:testDebugUnitTest --tests '*UsbSerialLifecycleTest'
```

A successful build does not establish OTG, radio, or actual board console behavior. Test USB CDC and CH340 separately on Windows Chrome/Edge and Android OTG, then test BLE authentication, `air watch`, Ctrl+C, and disconnect/reconnect with the board.

## Notes

- `android/` is generated by `npx cap add android` and is meant to be committed;
  build outputs (`android/**/build`, `.gradle`, `local.properties`) are ignored.
- The BLE plugin declares `BLUETOOTH_SCAN`/`BLUETOOTH_CONNECT` (API 31+) and the
  legacy location/Bluetooth permissions in its own manifest, so they merge
  automatically. Add `neverForLocation` only if the app never derives location.
- `@capacitor-community/bluetooth-le` 8.x uses options-object plugin calls but the
  `BleClient` wrapper keeps positional arguments, e.g.
  `BleClient.startNotifications(deviceId, service, characteristic, cb)`.
