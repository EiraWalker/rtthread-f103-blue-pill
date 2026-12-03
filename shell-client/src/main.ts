import { BpmSession } from './session';
import { Credentials, ZERO_UID_BINDING_ERROR } from './credentials';
import { LocalShell } from './local-shell';
import type { LocalCommand } from './local-shell';
import { MshPrompt, TerminalRouter } from './terminal-router';
import type { RemoteInput } from './terminal-router';
import { createTerminal, safeText } from './terminal';
import { ask, reveal } from './dialogs';
import { capabilities, defaultSerialSettings, devices, openBle, openSerial, serialPortChoices } from './transport';
import type { SerialSettings } from './transport';
import type { Transport } from './transport/transport';
import './style.css';

const node = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector)!;
const status = node<HTMLOutputElement>('#status');
const bleButton = node<HTMLButtonElement>('#ble');
const serialButton = node<HTMLButtonElement>('#serial');
const returnButton = node<HTMLButtonElement>('#disconnect');
const keyButton = node<HTMLButtonElement>('#key');
const terminal = createTerminal(node('#terminal'), (input) => router.input(input), (input) => router.binary(input));
const vault = new Credentials();
const password = { name: 'password', label: 'Unlock password', password: true };
const confirmation = { name: 'confirm', label: 'Confirm password', password: true };
const psk = { name: 'psk', label: '32-byte PSK (64 hex digits)', password: true };
const uid = { name: 'uid', label: 'Expected board UID (optional, 24 hex digits)', optional: true };
const nameField = { name: 'name', label: 'Credential name' };
let unlocked: { name: string; psk: Uint8Array; uid?: string } | undefined;
let keyGeneration = Symbol();
let keyOperation = false;
let active: Link | undefined;
let closing = false;

interface Link {
  opening: boolean;
  transport?: Transport;
  protocol?: BpmSession;
  promptTimeout?: ReturnType<typeof setTimeout>;
  key?: Uint8Array;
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
  serialButton.disabled = busy || !support.serial;
  returnButton.disabled = !active;
  keyButton.disabled = busy;
}

function lock() {
  keyGeneration = Symbol();
  unlocked?.psk.fill(0);
  unlocked = undefined;
}

type KeyAction = 'generate' | 'import' | 'replace' | 'unlock' | 'export' | 'delete' | 'passwd';

function manage(action: KeyAction, name?: string) {
  if (keyOperation || active || closing) { print('Finish the current operation first.'); return; }
  keyOperation = true;
  updateControls();
  const creation = action === 'generate' || action === 'import';
  const fields = name ? [] : [nameField];
  if (action === 'import' || action === 'replace') fields.push(psk);
  if (creation || action === 'replace') fields.push(uid);
  fields.push(password);
  if (creation) fields.push(confirmation);
  if (action === 'passwd') fields.push({ ...password, name: 'next', label: 'New unlock password' }, confirmation);
  const note = action === 'export' ? 'Exports the long-term PSK for manual provisioning. Do not share it.' :
    action === 'delete' ? 'Permanently delete the selected local credential.' : '';
  return ask(`Key ${action}`, fields, async (data) => {
    const selected = name ?? data.name ?? '';
    const generation = keyGeneration;
    const { password: pass = '', psk: hex = '', confirm = '', next = '' } = data;
    const expected = data.uid?.trim() || undefined;
    if ((creation && pass !== confirm) || (action === 'passwd' && next !== confirm)) throw new Error('Passwords do not match.');
    switch (action) {
      case 'generate': await vault.generate(selected, pass, expected); break;
      case 'import': await vault.import(selected, hex, pass, expected); break;
      case 'replace': await vault.replace(selected, hex, pass, expected); if (unlocked?.name === selected) lock(); break;
      case 'delete': await vault.delete(selected, pass); if (unlocked?.name === selected) lock(); break;
      case 'passwd': await vault.changePassword(selected, pass, next); if (unlocked?.name === selected) lock(); break;
      case 'unlock': {
        const secret = await vault.unlock(selected, pass);
        if (generation !== keyGeneration) { secret.psk.fill(0); print('Key unlock cancelled.'); return; }
        lock(); unlocked = { name: selected, ...secret }; break;
      }
      case 'export': {
        const secret = await vault.unlock(selected, pass);
        if (generation !== keyGeneration) { secret.psk.fill(0); print('Key export cancelled.'); return; }
        const value = Array.from(secret.psk, (byte) => byte.toString(16).padStart(2, '0')).join('');
        secret.psk.fill(0);
        await reveal(value);
        break;
      }
    }
    print(`Key ${action} complete.`);
  }, note, action === 'export' ? 'Authorize export' : action === 'delete' ? 'Delete key' : 'Confirm')
    .catch((error: unknown) => {
      // Errors from the credential store and Web Crypto are not logged with input data.
      const message = error instanceof Error ? error.message : '';
      print(message === 'Passwords do not match.' || message === ZERO_UID_BINDING_ERROR
        ? message : 'Key operation failed. Check the name, input, password or storage availability.');
    }).finally(() => { keyOperation = false; updateControls(); focus(); });
}

async function end(link: Link, reason = 'Disconnected.') {
  if (active !== link) return;
  active = undefined; closing = true;
  state('Returning to local');
  clearTimeout(link.promptTimeout);
  link.protocol?.dispose();
  link.key?.fill(0);
  terminal.write('\r\n');
  print(reason);
  router.returnLocal();
  try { await link.transport?.close(); }
  catch { /* The physical link may already be gone. */ }
  finally { if (!link.opening) { closing = false; if (!active) state('Local'); } }
}

function connect(open: () => Promise<Transport>, ble: boolean) {
  if (keyOperation) { print('Finish the current key operation first.'); return; }
  if (active || closing) { print('A link is already opening, active or closing.'); return; }
  if (ble && !unlocked) { print('Use key unlock <name> before connecting BLE.'); return; }
  const secret = ble ? unlocked : undefined;
  if (secret) unlocked = undefined;
  const link: Link = { opening: true, key: secret?.psk };
  active = link;
  router.connecting();
  state(ble ? 'Choosing BLE' : 'Choosing Serial');
  return (async () => {
    try {
      const transport = await open();
      if (active !== link) { await transport.close(); return; }
      link.opening = false;
      link.transport = transport;
      const input: RemoteInput = {
        send: (data) => link.protocol ? link.protocol.send(data) : transport.write(data),
        close: () => { void end(link); },
        fail: (error) => { void end(link, error instanceof Error ? error.message : 'Remote write failed.'); },
      };
      transport.setDisconnectHandler((error) => { void end(link, error?.message ?? 'Physical connection closed.'); });
      if (active !== link) return;
      router.attach(input, !secret);
      if (!secret) {
        print(`Serial open: ${transport.label}. Raw local console; press Enter for a prompt.`);
        state('Serial · raw');
        transport.setReceiver((data) => { if (active === link) terminal.write(data); });
        return;
      }
      let authenticated = false;
      let zeroUid = false;
      const prompt = new MshPrompt();
      const ready = () => {
        clearTimeout(link.promptTimeout);
        router.enable(input);
        state(zeroUid ? 'BLE · MSH · UID all zeros (not unique)' : 'BLE · MSH');
      };
      let promptSeen = false;
      state('BLE · authenticating');
      print('BLE link open. Authenticating BPM1 (no encryption).');
      link.protocol = new BpmSession(transport, (data) => {
        if (active !== link) return;
        const firstPrompt = !promptSeen && prompt.observe(data);
        promptSeen ||= firstPrompt;
        terminal.write(data);
        if (firstPrompt && authenticated) ready();
      }, (error) => { void end(link, error.message); });
      const actualUid = await link.protocol.authenticate(secret.psk, secret.uid);
      secret.psk.fill(0);
      if (active !== link) return;
      authenticated = true;
      zeroUid = /^0{24}$/.test(actualUid);
      if (promptSeen) ready();
      else {
        state('BLE · awaiting MSH');
        link.promptTimeout = setTimeout(() => { void end(link, 'No authenticated MSH prompt; reconnect.'); }, 4000);
      }
    } catch (error) {
      await end(link, error instanceof Error ? error.message : 'Could not connect.');
    } finally {
      if (link.opening) { link.opening = false; closing = false; state('Local'); }
      link.key?.fill(0);
      focus();
    }
  })();
}

async function serialDialog() {
  if (!capabilities().serial || active || closing || keyOperation) return;
  const defaults = defaultSerialSettings;
  const choices = serialPortChoices();
  let portOptions: { value: string; label: string }[] = [];
  if (choices) {
    try { portOptions = (await choices).map(({ id, label }) => ({ value: id, label: `${id}: ${label}` })); }
    catch { print('Could not list Android USB serial devices.'); focus(); return; }
    if (active || closing || keyOperation) return;
    if (!portOptions.length) { print('No USB serial device attached. Check the OTG connection.'); focus(); return; }
  }
  await ask('Serial settings', [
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
    return connect(() => openSerial(settings), false);
  }, 'Default: 115200, 8N1, no flow control, DTR/RTS off. Opening some adapters can still pulse these lines.', 'Choose device').finally(focus);
}

const commands: Record<string, LocalCommand> = {
  status: { usage: 'status', description: 'Show current mode, transports and key lock state', run: () => {
    const support = capabilities();
    print(`${status.value}; BLE ${support.ble ? 'available' : 'unavailable'}; Serial ${support.serial ? 'available' : 'unavailable'}; key ${unlocked?.name ?? 'locked'}`);
  } },
  devices: { usage: 'devices', description: 'List known or attached devices; connect opens the system picker', run: async () => {
    const available = await devices();
    if (available.length) available.forEach(print);
    else print('No authorized or attached devices. Use a connect command to select one.');
  } },
  'connect ble': { usage: 'connect ble', description: 'Choose BLE and authenticate with the unlocked key', run: () => connect(openBle, true) },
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
  'key lock': { usage: 'key lock', description: 'Clear the unlocked PSK from the client', run: () => { lock(); print('Locked.'); } },
};
const keyDescriptions: Record<KeyAction, string> = {
  generate: 'Generate and encrypt a new random PSK', import: 'Encrypt a PSK from hidden input',
  replace: 'Replace an existing encrypted PSK', unlock: 'Unlock for the next BLE connection',
  export: 'Authorize temporary plaintext export in a dialog', delete: 'Delete a credential after unlocking',
  passwd: 'Change the local encryption password',
};
for (const [action, description] of Object.entries(keyDescriptions) as [KeyAction, string][]) {
  commands[`key ${action}`] = { usage: `key ${action} [name]`, description, run: (args) => {
    if (args.length > 1) { print('Supply only an optional name. Enter secrets in the dialog.'); return; }
    return manage(action, args[0]);
  } };
}

const local = new LocalShell((text) => terminal.write(text), () => terminal.reset(), commands);
const router = new TerminalRouter(local);
bleButton.onclick = () => { void connect(openBle, true); };
serialButton.onclick = () => { void serialDialog(); };
returnButton.onclick = () => { if (active) void end(active); focus(); };
keyButton.onclick = () => { void ask('Local credentials', [{ name: 'action', label: 'Action', options: Object.keys(keyDescriptions) }],
  ({ action }) => manage(action as KeyAction)); };
const keys: Readonly<Record<string, string>> = {
  'ctrl-c': '\x03', tab: '\t', escape: '\x1b', up: '\x1b[A', down: '\x1b[B', left: '\x1b[D', right: '\x1b[C',
};
for (const button of document.querySelectorAll<HTMLButtonElement>('[data-key]')) {
  button.onclick = () => { router.input(keys[button.dataset.key ?? ''] ?? ''); focus(); };
}
window.addEventListener('pagehide', () => { lock(); if (active) void end(active); });
print('Type help for local commands. Ctrl+] returns from a remote session.');
local.activate(); state('Local'); focus();
