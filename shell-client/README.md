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
| `@capacitor/clipboard` | 8.0.1 |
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
- **BLE:** Run `connect ble` or click **Connect BLE**, choose a saved Profile, then choose a compatible peripheral in the device picker. Only authenticated output is displayed and input is enabled after the native MSH prompt. BPM1 does not encrypt traffic. `@AIR` records are isolated and discarded. A bound UID must match the authenticated board. For boards that report all zeros, leave the binding blank: a valid PSK still works, with a warning that the UID is not unique. The firmware controls session inactivity. If it revokes the session without dropping BLE, return to local and reconnect.
- **Serial:** Run `connect serial` or click **Connect Serial**. Choose a browser port or an attached Android OTG device and approve OS access. The default is 115200, 8N1, no flow control, DTR/RTS off. Some OS/adapter combinations may pulse lines when opening; do not wire them to reset while testing. Unsupported flow-control/line settings are rejected. Press Enter for the board prompt if necessary.
- **Return to local:** Ctrl+] or **Return to local** closes the physical link without sending Ctrl+] to the device. Detach or link errors also return to `local />`. The touch toolbar offers Ctrl+C, Tab, Esc and arrows.
- **Copy or interrupt:** With the terminal focused, Ctrl+C copies its selection; without a selection it keeps its normal interrupt behavior. Ctrl+Insert copies the selection or does nothing when there is none. The toolbar's **Ctrl+C** always sends the interrupt, even with text selected. These shortcuts work the same in Local, BLE and Serial Shell and do not override copy in dialogs. Ctrl+Shift+C is not required.
- **Clipboard availability:** Web copy uses the browser clipboard on HTTPS or localhost; Android uses the native clipboard with a keyboard that delivers these shortcuts. If copying fails, the terminal shows a notice, keeps the selection, and sends no interrupt. Check browser clipboard permissions, or use **Ctrl+C** on the toolbar if you meant to interrupt.

### Profile manufacturer filter

- Use `key pair [name]` or **Keys → pair** and select the board’s **trusted USB CDC/UART console**. Automatic first-time provisioning requires firmware with a distinct initial-only hidden prompt; `@PROFILE1 READY` alone does not establish that it is safe to write a new key.
- The app requests a clean prompt with local Ctrl+U and waits for `@PROFILE1 READY` and the native MSH prompt before sending `ble profile`. No Bluetooth scan, Bluetooth chooser, OS bonding, or MSH enable command is used. If the board reports busy, close the existing BLE link yourself and start again.
- The board’s Manufacturer Specific Data pre-fills the little-endian Company Identifier and any remaining bytes as the Data Prefix. Mask starts blank; shorten or mask changing bytes, or turn the filter off. If the board reports no Manufacturer Data, leave the filter off or enter it manually.
- If a PSK already exists on the board, enter it in the masked field to save a local Profile; pairing does not change the board’s key. This read-only workflow also works on older firmware that supports the wired `ble profile` query. Otherwise, **Save Profile** rechecks the board’s key status and runs `ble key set`. Only after the exact initial-only prompt (`ble: enter 64 hex digits for initial PSK, then Enter (hidden); Ctrl+C cancels`) does pairing generate a PSK and commit the encrypted local Profile. If local storage fails, pairing cancels hidden input without sending a key. After a successful local save, the key travels over the trusted cable, not Bluetooth, and pairing traffic is not displayed.
- The legacy hidden prompt does not distinguish first-time provisioning from replacement. If the app sees it, it closes the port without sending a key or saving a new Profile. Cancel hidden input with Ctrl+C on the board’s local console, then use manual key import and filter editing, or update the firmware before retrying first-time provisioning.
- After Ctrl+C or a timeout during hidden input, reconnect to the same trusted local console and press Enter to clear the board’s input quarantine before retrying. The app does not send Enter automatically.
- If the board asks to replace a key, pairing answers `n`, waits for the cancellation and MSH prompt, and reports that a key is already configured. No new Profile or PSK is created. If a PSK was sent but the board did not acknowledge the save, keep the encrypted Profile: the board may have saved the same key. Check the board before retrying or deleting the local copy.
- Automatic first-time provisioning requires Web Locks. Another tab of this client cannot delete or replace the new local Profile while provisioning is in progress. If locks are unavailable, configure the PSK manually over the trusted cable, then import it locally. Unplugging or losing the serial command boundary during review closes the pairing dialog and clears the masked input.
- Use `key filter [name]` or **Keys → filter** to save or remove a Profile's default. The Company Identifier is an integer from 0 to 65535 (decimal or `0x` notation in the form). The optional Data Prefix is a sequence of hex byte pairs. The optional Mask must have the same byte count as the Data Prefix and is only valid with a prefix. With only a company ID, the filter matches by company ID alone.
- In **Connect BLE**, selecting a Profile loads its stored values and enables the filter if configured; otherwise it stays off. `connect ble --manufacturer-filter enable` or `connect ble --manufacturer-filter disable` overrides that initial setting. You can change the switch and values for this attempt without saving them.
- Discovery uses Web Bluetooth's `manufacturerData` selector or the Android plugin's native scan filter. The app doesn't reopen an unfiltered picker if the platform rejects the request, or if nothing matches. This is an advertisement filter, not device authentication; no manufacturer ID, device name, MAC address or payload pattern is built in.
- `key export-profile [name]` and `key import-profile` (or the same actions in **Keys**) exchange Profile JSON. It contains `version` (currently `1`), `name`, the hex `psk`, optional `uid`, and optional `manufacturerData` with a numeric `companyIdentifier` and optional hex `dataPrefix`/`mask`. **Exported JSON contains the plaintext PSK**; handle it like the key itself. Import it in the masked dialog, not on the command line. The existing raw PSK export remains available for provisioning.

IndexedDB stores AES-256-GCM ciphertext, authenticated name/UID/manufacturer data metadata and a non-extractable Web Crypto wrapping key for each record. Editing or removing a saved filter is an atomic credential update; it preserves the PSK and UID. The same browser origin or Android app can decrypt automatically. This avoids storing plaintext PSK bytes, but it does not protect against malicious code in that origin/app or compromise of its local profile. The Web origin and Android app store credentials separately. Temporary byte buffers are cleared on a best-effort basis; JavaScript cannot guarantee memory erasure.

The v3 credential store does not read or modify earlier databases. Re-import the existing PSK and any previous UID binding. If needed, export the raw PSK in the previous client first (unlock it there only if that version used a password). No board-side key change is required.

For the browser regressions, install Python Playwright and use a local Chrome. Run `npm run build`, then run the scripts in `tests/browser/`: `manufacturer_filter.py`, `wired_profile.py`, `terminal_copy.py`, and `terminal_copy_remote.py`. They serve `dist` on temporary loopback ports and do not need hardware or real credentials. The copy tests use real Chromium and xterm, a mocked Android clipboard bridge endpoint, and simulated BLE and serial devices. They do not replace testing with a physical keyboard in the Android app.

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

To verify Android copy, use a hardware keyboard to select and copy a word from the terminal with Ctrl+C and Ctrl+Insert, then paste into another app. With the selection still active, confirm the toolbar **Ctrl+C** sends an interrupt instead of copying. Repeat in Local, BLE and Serial Shell; check the keyboard Ctrl+C also interrupts when no text is selected.

## Notes

- `android/` is generated by `npx cap add android` and is meant to be committed;
  build outputs (`android/**/build`, `.gradle`, `local.properties`) are ignored.
- The BLE plugin declares `BLUETOOTH_SCAN`/`BLUETOOTH_CONNECT` (API 31+) and the
  legacy location/Bluetooth permissions in its own manifest, so they merge
  automatically. Add `neverForLocation` only if the app never derives location.
- `@capacitor-community/bluetooth-le` 8.x uses options-object plugin calls but the
  `BleClient` wrapper keeps positional arguments, e.g.
  `BleClient.startNotifications(deviceId, service, characteristic, cb)`.
