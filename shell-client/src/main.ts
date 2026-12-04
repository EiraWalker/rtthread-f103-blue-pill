import { BpmSession } from './session';
import { Credentials, CREDENTIAL_NAME_MAX, PROFILE_EDIT_STALE, ZERO_UID_BINDING_ERROR } from './credentials';
import type { CredentialSelection } from './credentials';
import { LocalShell } from './local-shell';
import type { LocalCommand } from './local-shell';
import { MshPrompt, TerminalRouter } from './terminal-router';
import type { RemoteInput } from './terminal-router';
import { createTerminal, safeText } from './terminal';
import { ask, reveal } from './dialogs';
import { capabilities, defaultSerialSettings, devices, openBle, openSerial, openTcp, serialPortChoices } from './transport';
import type { SerialSettings } from './transport';
import { deadline } from './transport/transport';
import type { Transport } from './transport/transport';
import { tcpEndpoint, TCP_DEFAULT_PORT } from './transport/tcp-android';
import { askBleProfile, askNewBleProfile, BLE_USAGE, manufacturerOverride } from './ble-profile-dialog';
import { WiredProfile, WiredProfileError } from './wired-profile';
import './style.css';

const CREDENTIAL_READ_MS = 5_000;

const node = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
const status = node<HTMLOutputElement>('#status');
const bleButton = node<HTMLButtonElement>('#ble');
const tcpButton = node<HTMLButtonElement>('#tcp');
const serialButton = node<HTMLButtonElement>('#serial');
const returnButton = node<HTMLButtonElement>('#disconnect');
const keyButton = node<HTMLButtonElement>('#key');
const terminal = createTerminal(node('#terminal'), (input) => router.input(input), (input) => router.binary(input));
const vault = new Credentials();
const psk = { name: 'psk', label: '32-byte PSK (64 hex digits)', password: true };
const profileJson = { name: 'profile', label: 'Profile JSON', password: true, maxLength: 262144 };
const uid = { name: 'uid', label: 'Expected board UID (optional, 24 hex digits)', optional: true };
const nameField = { name: 'name', label: 'Credential name', maxLength: CREDENTIAL_NAME_MAX };
let pageLifetime = Symbol();
let pairingAbort: AbortController | undefined;
let keyOperation = false;
let active: Link | undefined;
let closing = false;

type ConnectionMode = { security: 'raw-serial' } |
  { security: 'bpm1'; medium: 'BLE' | 'TCP'; credential: CredentialSelection };

interface Link {
  abort: AbortController;
  opening: boolean;
  transport?: Transport;
  protocol?: BpmSession;
  promptTimeout?: ReturnType<typeof setTimeout>;
}

const print = (text: string) => terminal.writeln(safeText(text));
const focus = () => terminal.focus();

function state(text: string) {
  status.value = text;
  updateControls();
}

function updateControls() {
  const support = capabilities();
  const busy = Boolean(active) || closing || keyOperation;
  bleButton.disabled = busy || !support.ble;
  tcpButton.disabled = busy || !support.tcp;
  tcpButton.title = support.tcp ? '' : 'Raw TCP is only available in the Android app.';
  serialButton.disabled = busy || !support.serial;
  returnButton.disabled = !active;
  keyButton.disabled = busy;
}

type KeyAction = 'pair' | 'generate' | 'import' | 'replace' | 'export' | 'delete' | 'filter' | 'import-profile' | 'export-profile';

function manage(action: KeyAction, name?: string) {
  if (keyOperation || active || closing) { print('Finish the current operation first.'); return; }
  keyOperation = true;
  updateControls();
  return keyOperationDialog(action, name).catch((error: unknown) => {
    // Errors from the credential store and Web Crypto are not logged with input data.
    const message = error instanceof Error ? error.message : '';
    print(message === ZERO_UID_BINDING_ERROR || message === PROFILE_EDIT_STALE
      ? message : 'Key operation failed. Check the name, input or storage availability.');
  }).finally(() => { keyOperation = false; updateControls(); focus(); });
}

async function keyOperationDialog(action: KeyAction, name?: string) {
  if (action === 'pair') return pairBleProfile(name);
  const lifetime = pageLifetime;
  if (action === 'filter') {
    const profiles = (await deadline(vault.list(), CREDENTIAL_READ_MS, 'Read Profiles')).filter((profile) => !name || profile.name === name);
    if (lifetime !== pageLifetime || document.hidden) return;
    if (!profiles.length) { print('No matching Profile.'); return; }
    return askBleProfile(profiles, 'edit', async (profile, filter) => {
      await vault.setManufacturerData(profile.name, filter, profile);
      print('Key filter complete.');
    });
  }
  const creation = action === 'generate' || action === 'import';
  const fields = [];
  if (!name && action !== 'import-profile') {
    if (creation) fields.push(nameField);
    else {
      const profiles = await deadline(vault.list(), CREDENTIAL_READ_MS, 'Read Profiles');
      if (lifetime !== pageLifetime || document.hidden) return;
      if (!profiles.length) { print('No saved Profiles.'); return; }
      fields.push({ name: 'name', label: 'Profile', options: [
        { value: '', label: 'Choose a Profile' }, ...profiles.map((profile) => profile.name),
      ] });
    }
  }
  if (action === 'import' || action === 'replace') fields.push(psk);
  if (creation || action === 'replace') fields.push(uid);
  if (action === 'import-profile') fields.push(profileJson);
  const exporting = action === 'export' || action === 'export-profile';
  const note = exporting ? 'This export contains the long-term PSK. Do not share it.' :
    action === 'delete' ? 'Permanently delete the selected local credential.' : '';
  return ask(`Key ${action}`, fields, async (data) => {
    const selected = name ?? data.name ?? '';
    const expected = data.uid?.trim() || undefined;
    switch (action) {
      case 'generate': await vault.generate(selected, expected); break;
      case 'import': await vault.import(selected, data.psk ?? '', expected); break;
      case 'replace': await vault.replace(selected, data.psk ?? '', expected); break;
      case 'delete': await vault.delete(selected); break;
      case 'import-profile': await vault.importProfile(data.profile ?? ''); break;
      case 'export-profile': {
        let value = await vault.exportProfile(selected);
        if (lifetime !== pageLifetime || document.hidden) return;
        const exportDialog = reveal(value, 'profile');
        value = '';
        await exportDialog;
        break;
      }
      case 'export': {
        const secret = await vault.load(selected);
        let value: string;
        try {
          if (lifetime !== pageLifetime || document.hidden) return;
          value = Array.from(secret.psk, (byte) => byte.toString(16).padStart(2, '0')).join('');
        } finally { secret.psk.fill(0); }
        const exportDialog = reveal(value);
        value = '';
        await exportDialog;
        break;
      }
    }
    print(`Key ${action} complete.`);
  }, note, exporting ? 'Authorize export' : action === 'delete' ? 'Delete key' : 'Confirm');
}

async function pairBleProfile(name?: string) {
  if (!capabilities().serial) { print('Wired pairing requires USB serial. Use key import or key import-profile instead.'); return; }
  const controller = new AbortController();
  pairingAbort = controller;
  const { signal } = controller;
  let wired: WiredProfile | undefined;
  let localSaved = false;
  try {
    const transport = await chooseSerial('Pair BLE Profile over Serial', (settings) => {
      state('Pairing · choosing serial');
      return openSerial(settings, signal).catch(() => {
        if (!signal.aborted) print('No serial port opened. Check the selected port, permissions and settings.');
      });
    }, 'Select only the board’s trusted USB CDC/UART console. No Bluetooth scan or connection is used.', signal);
    if (!transport) return;
    const session = wired = new WiredProfile(transport, signal);
    signal.throwIfAborted();
    state('Pairing · reading board');
    const { manufacturerData, configured } = await session.read();
    if (signal.aborted || document.hidden) return;
    state('Pairing · review');
    const fields = [...(name ? [] : [nameField]), ...(configured ? [{ ...psk, label: 'Existing PSK (64 hex digits)' }] : []), uid];
    const note = (manufacturerData ? 'Review the filter values read from the board. ' : 'The board reports no Manufacturer Data; you may leave the filter off or enter it manually. ') +
      (configured ? 'Enter the board’s existing PSK to save it locally. The board will not be changed.'
        : 'If the board is ready for a new PSK, the app saves an encrypted copy before sending it over this trusted cable.');
    await askNewBleProfile(fields, manufacturerData, note, async (data, filter) => {
      signal.throwIfAborted();
      session.ensureReady();
      state('Pairing · saving Profile');
      const selected = name ?? data.name ?? '';
      const expected = data.uid?.trim() || undefined;
      if (configured) {
        await vault.import(selected, data.psk ?? '', expected, filter);
      } else {
        state('Pairing · provisioning board');
        let provisioning = true;
        try {
          await vault.withProvisioningLock(selected, () => session.provision(async () => {
            const secret = await vault.generateForProvisioning(selected, expected, filter);
            if (provisioning) localSaved = true;
            else if (!signal.aborted) print('Encrypted Profile saved after pairing stopped; its key was not sent to the board.');
            return secret;
          }));
        } finally { provisioning = false; }
      }
      print('BLE Profile saved.');
    }, session.closedSignal);
    session.closedSignal.throwIfAborted();
  } catch (error) {
    if (!signal.aborted) {
      if (localSaved) print('Encrypted Profile retained; board provisioning was not confirmed. Check the board before retrying.');
      if (error instanceof WiredProfileError) print(error.message);
      else if (!localSaved) throw error;
    }
  } finally {
    try { await wired?.close(); }
    catch { if (!signal.aborted) print('Could not close the pairing port. Disconnect the cable before retrying.'); }
    if (wired?.needsLocalResync) print('If hidden input was interrupted, press Enter on the same trusted USB/UART console before retrying.');
    pairingAbort = undefined;
    state('Local');
  }
}

async function end(link: Link, reason = 'Disconnected.') {
  if (active !== link) return;
  active = undefined; closing = true;
  link.abort.abort();
  state('Returning to local');
  clearTimeout(link.promptTimeout);
  link.protocol?.dispose();
  terminal.write('\r\n');
  print(reason);
  router.returnLocal();
  try { await link.transport?.close(); }
  catch { /* The physical link may already be gone. */ }
  finally { if (!link.opening) { closing = false; if (!active) state('Local'); } }
}

function connectionError(mode: ConnectionMode, error: unknown): string {
  if (!(error instanceof Error)) return 'Could not connect.';
  if (mode.security !== 'bpm1' || mode.medium !== 'BLE') return error.message;
  // Preserve the direct BLE diagnostics for both a rejected handshake and a
  // later disconnect, without naming a GATT characteristic inside BPM1.
  return error.message === 'BPM1 transport disconnected' ? 'BLE transport disconnected' :
    error.message.replace('BPM1 stream', 'FFE2');
}

function connect(open: (signal: AbortSignal) => Promise<Transport>, mode: ConnectionMode) {
  if (keyOperation) { print('Finish the current key operation first.'); return; }
  if (active || closing) { print('A link is already opening, active or closing.'); return; }
  const link: Link = { opening: true, abort: new AbortController() };
  active = link;
  router.connecting();
  state(mode.security === 'raw-serial' ? 'Choosing Serial' : mode.medium === 'BLE' ? 'Choosing BLE' : 'Opening TCP');
  return (async () => {
    try {
      const transport = await open(link.abort.signal);
      if (active !== link) { await transport.close(); return; }
      link.opening = false;
      link.transport = transport;
      const kind = mode.security === 'raw-serial' ? 'serial' : mode.medium === 'BLE' ? 'ble' : 'tcp';
      if (transport.kind !== kind) throw new Error('Unexpected transport for this connection');
      const input: RemoteInput = {
        send: (data) => mode.security === 'raw-serial' ? transport.write(data) :
          link.protocol?.send(data) ?? Promise.reject(new Error('BPM1 session is not ready')),
        close: () => { void end(link); },
        fail: (error) => { void end(link, error instanceof Error ? error.message : 'Remote write failed.'); },
      };
      transport.setDisconnectHandler((error) => { void end(link, error?.message ?? 'Physical connection closed.'); });
      if (active !== link) return;
      router.attach(input, mode.security === 'raw-serial');
      if (mode.security === 'raw-serial') {
        print(`Serial open: ${transport.label}. Raw local console; press Enter for a prompt.`);
        state('Serial · raw');
        transport.setReceiver((data) => { if (active === link) terminal.write(data); });
        return;
      }
      const { medium, credential } = mode;
      let authenticated = false;
      let zeroUid = false;
      const prompt = new MshPrompt();
      const ready = () => {
        clearTimeout(link.promptTimeout);
        router.enable(input);
        state(`${medium} · MSH${zeroUid ? ' · UID all zeros (not unique)' : ''}`);
      };
      let promptSeen = false;
      state(`${medium} · reading credential`);
      const read = vault.load(credential.name, credential.revision);
      let secret: Awaited<typeof read>;
      try {
        secret = await deadline(read, CREDENTIAL_READ_MS, `Read local ${medium} credential`);
      } catch (error) {
        // IndexedDB/Web Crypto work may settle after the deadline. Discard any
        // plaintext it returns without letting it start a new authentication.
        void read.then(({ psk }) => { psk.fill(0); }, () => {});
        throw error;
      }
      let authentication: Promise<string>;
      try {
        if (active !== link) return;
        state(`${medium} · authenticating`);
        print(`${medium} link open. Authenticating BPM1 (no encryption).`);
        link.protocol = new BpmSession(transport, (data) => {
          if (active !== link) return;
          const firstPrompt = !promptSeen && prompt.observe(data);
          promptSeen ||= firstPrompt;
          terminal.write(data);
          if (firstPrompt && authenticated) ready();
        }, (error) => { void end(link, connectionError(mode, error)); });
        authentication = link.protocol.authenticate(secret.psk, secret.uid);
      } finally { secret.psk.fill(0); }
      const actualUid = await authentication;
      if (active !== link) return;
      authenticated = true;
      zeroUid = /^0{24}$/.test(actualUid);
      if (promptSeen) ready();
      else {
        state(`${medium} · awaiting MSH`);
        link.promptTimeout = setTimeout(() => { void end(link, 'No authenticated MSH prompt; reconnect.'); }, 4000);
      }
    } catch (error) {
      await end(link, connectionError(mode, error));
    } finally {
      if (link.opening) { link.opening = false; closing = false; state('Local'); }
      focus();
    }
  })();
}

async function bleDialog(override?: boolean) {
  if (!capabilities().ble) { print('Bluetooth LE is unavailable on this platform or origin.'); return; }
  if (active || closing || keyOperation) return;
  const lifetime = pageLifetime;
  try {
    const credentials = await deadline(vault.listForConnection(), CREDENTIAL_READ_MS, 'Read Profiles');
    if (lifetime !== pageLifetime || active || closing || keyOperation) return;
    if (!credentials.length) {
      print('No saved Profiles. Use Keys → import or import-profile first.');
      return;
    }
    await askBleProfile(credentials, 'connect', (profile, filter) => connect(() => openBle(filter), { security: 'bpm1', medium: 'BLE', credential: profile }), override);
  } catch {
    print('Could not read local credentials.');
  } finally { focus(); }
}

async function tcpDialog() {
  if (!capabilities().tcp) { print('Raw TCP is only available in the Android app.'); return; }
  if (active || closing || keyOperation) return;
  const lifetime = pageLifetime;
  try {
    const profiles = await deadline(vault.listForConnection(), CREDENTIAL_READ_MS, 'Read Profiles');
    if (lifetime !== pageLifetime || document.hidden || active || closing || keyOperation) return;
    if (!profiles.length) { print('No saved Profiles. Use Keys → import or import-profile first.'); return; }
    await ask('Connect TCP', [
      { name: 'host', label: 'Host name or IP address', maxLength: 253 },
      { name: 'port', label: 'TCP port', value: String(TCP_DEFAULT_PORT), maxLength: 5 },
      { name: 'profile', label: 'Profile', options: [{ value: '', label: 'Choose a Profile' },
        ...profiles.map(({ name }) => name)] },
    ], (data) => {
      const credential = profiles.find(({ name }) => name === data.profile);
      if (!credential) return;
      try {
        const endpoint = tcpEndpoint(data.host ?? '', data.port ?? '');
        return connect((signal) => openTcp(endpoint, signal), { security: 'bpm1', medium: 'TCP', credential });
      } catch (error) {
        print(error instanceof Error ? error.message : 'Invalid TCP endpoint.');
      }
    }, 'Use the ESP bridge’s tailnet address. BPM1 authenticates the board but does not encrypt traffic.', 'Connect');
  } catch {
    print('Could not read local credentials.');
  } finally { focus(); }
}

async function chooseSerial<T>(heading: string, action: (settings: SerialSettings) => T, note = '', signal?: AbortSignal) {
  const defaults = defaultSerialSettings;
  const choices = serialPortChoices();
  let portOptions: { value: string; label: string }[] = [];
  if (choices) {
    try { portOptions = (await choices).map(({ id, label }) => ({ value: id, label: `${id}: ${label}` })); }
    catch { print('Could not list Android USB serial devices.'); focus(); return; }
    if (!portOptions.length) { print('No USB serial device attached. Check the OTG connection.'); focus(); return; }
  }
  if (active || closing || (signal ? signal.aborted : keyOperation)) return;
  return ask(heading, [
    { name: 'baud', label: 'Baud rate', value: String(defaults.baudRate) },
    { name: 'data', label: 'Data bits', value: String(defaults.dataBits), options: ['8', '7'] },
    { name: 'stop', label: 'Stop bits', value: String(defaults.stopBits), options: ['1', '2'] },
    { name: 'parity', label: 'Parity', value: defaults.parity, options: ['none', 'even', 'odd'] },
    { name: 'flow', label: 'Flow control', value: defaults.flowControl, options: ['none', 'hardware', 'software'] },
    { name: 'dtr', label: 'DTR', value: defaults.dtr ? 'on' : 'off', options: ['off', 'on'] },
    { name: 'rts', label: 'RTS', value: defaults.rts ? 'on' : 'off', options: ['off', 'on'] },
    ...(portOptions.length ? [{ name: 'device', label: 'Android USB device', options: portOptions }] : []),
  ], (data) => {
    const settings = {
      baudRate: Number(data.baud), dataBits: Number(data.data), stopBits: Number(data.stop), parity: data.parity,
      flowControl: data.flow, dtr: data.dtr === 'on', rts: data.rts === 'on', deviceId: data.device,
    } as SerialSettings;
    if (!signal?.aborted) return action(settings);
  }, `${note ? `${note} ` : ''}Default: 115200, 8N1, no flow control, DTR/RTS off. Opening some adapters can still pulse these lines.`,
  'Choose device', undefined, signal);
}

async function serialDialog() {
  if (!capabilities().serial || active || closing || keyOperation) return;
  await chooseSerial('Serial settings', (settings) => connect(() => openSerial(settings), { security: 'raw-serial' })).finally(focus);
}

const commands: Record<string, LocalCommand> = {
  status: { usage: 'status', description: 'Show current mode and transports', run: () => {
    const support = capabilities();
    print(`${status.value}; BLE ${support.ble ? 'available' : 'unavailable'}; Serial ${support.serial ? 'available' : 'unavailable'}; TCP ${support.tcp ? 'available' : 'unavailable'}`);
  } },
  devices: { usage: 'devices', description: 'List known or attached devices; connect opens the system picker', run: async () => {
    if (pairingAbort) return;
    const available = await devices();
    if (available.length) available.forEach(print);
    else print('No authorized or attached devices. Use a connect command to select one.');
  } },
  'connect ble': { usage: BLE_USAGE, description: 'Choose a Profile and BLE device', run: (args) => bleDialog(manufacturerOverride(args)) },
  'connect tcp': { usage: 'connect tcp', description: 'Enter a TCP host and port and choose a Profile', run: (args) => {
    if (args.length) throw new Error('connect tcp (enter host, port and Profile in the dialog)');
    return tcpDialog();
  } },
  'connect serial': { usage: 'connect serial', description: 'Set serial parameters and choose a port', run: async () => { await serialDialog(); } },
  disconnect: { usage: 'disconnect', description: 'Return to local (Ctrl+] from remote)', run: () => { if (active) return end(active); print('Already local.'); } },
  'key list': { usage: 'key list', description: 'List names and optional bound board UIDs', run: async () => {
    const keys = await vault.list();
    if (!keys.length) print('No stored credentials.');
    for (const key of keys) {
      const label = key.uid && /^0{24}$/.test(key.uid) ? 'all zeros (not unique)' : key.uid;
      print(`${key.name}${label ? ` · UID ${label}` : ''}`);
    }
  } },
};
const keyDescriptions: Record<KeyAction, string> = {
  pair: 'Read the manufacturer filter and pair a BLE Profile over trusted serial',
  generate: 'Generate and encrypt a new random PSK', import: 'Encrypt a PSK from hidden input',
  replace: 'Replace an existing encrypted PSK',
  export: 'Authorize temporary plaintext export in a dialog', delete: 'Delete a local credential',
  filter: 'Save or clear the Profile manufacturer filter',
  'import-profile': 'Import Profile JSON from hidden input', 'export-profile': 'Authorize temporary Profile JSON export',
};
for (const [action, description] of Object.entries(keyDescriptions) as [KeyAction, string][]) {
  const usage = action === 'import-profile' ? 'key import-profile' : `key ${action} [name]`;
  commands[`key ${action}`] = { usage, description, run: (args) => {
    if (action === 'import-profile' && args.length) throw new Error(usage);
    if (args.length > 1) { print('Supply only an optional name. Enter secrets in the dialog.'); return; }
    return manage(action, args[0]);
  } };
}

const local = new LocalShell((text) => terminal.write(text), () => terminal.reset(), commands);
const router = new TerminalRouter(local);
bleButton.onclick = () => { void bleDialog(); };
tcpButton.onclick = () => { void tcpDialog(); };
serialButton.onclick = () => { void serialDialog(); };
returnButton.onclick = () => { if (active) void end(active); focus(); };
keyButton.onclick = () => { if (!keyOperation && !active && !closing) void ask('Local credentials',
  [{ name: 'action', label: 'Action', options: Object.keys(keyDescriptions) }], ({ action }) => manage(action as KeyAction)); };
const keys: Readonly<Record<string, string>> = {
  'ctrl-c': '\x03', tab: '\t', escape: '\x1b', up: '\x1b[A', down: '\x1b[B', left: '\x1b[D', right: '\x1b[C',
};
for (const button of document.querySelectorAll<HTMLButtonElement>('[data-key]')) {
  button.onclick = () => { router.input(keys[button.dataset.key ?? ''] ?? ''); focus(); };
}
window.addEventListener('pagehide', () => {
  pageLifetime = Symbol();
  pairingAbort?.abort();
  node<HTMLDialogElement>('#modal').close();
  if (active) void end(active);
});
print('Type help for local commands. Ctrl+] returns from a remote session.');
local.activate(); state('Local'); focus();
