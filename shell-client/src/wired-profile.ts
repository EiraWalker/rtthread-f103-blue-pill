import type { ManufacturerData } from './transport/manufacturer-data';
import { deadline, type Transport } from './transport/transport';

const encoder = new TextEncoder();
const prompt = 'msh >';
const resetPrompt = '\x1b[0mmsh >';
const readyLine = '@PROFILE1 READY';
const profilePrefix = '@PROFILE1 MFG ';
const initialLine = 'ble: enter 64 hex digits for initial PSK, then Enter (hidden); Ctrl+C cancels';
const legacyHiddenLine = 'ble: enter 64 hex digits, then Enter (hidden); Ctrl+C cancels';
const replaceLine = 'ble: replace existing key? (y/n)';
const stepMs = 5_000;
const storageTimeout = 'Saving the encrypted BLE Profile timed out. Check local Profiles before retrying.';
const maxLine = profilePrefix.length + 2 * 254;
const maxStepBytes = 4_096;
const hex = '0123456789abcdef';

const commands = {
  profile: 'ble profile',
  status: 'ble key status',
  arm: 'ble key set',
  decline: 'n',
} as const;

// Only errors constructed from fixed protocol messages reach the UI.
export class WiredProfileError extends Error {}

type Phase = keyof typeof commands | 'sync' | 'save';
type Reply = ManufacturerData | 'none' | 'configured' | 'unconfigured' | 'initial' | 'replace' | 'canceled' | 'saved';

interface Pending {
  phase: Phase;
  reply?: Reply;
  echoSeen: boolean;
  readySeen: boolean;
  endSeen: boolean;
  writeDone: boolean;
  received: number;
  timer: ReturnType<typeof setTimeout>;
  resolve: (reply?: Reply) => void;
  reject: (error: Error) => void;
}

function matches(bytes: Uint8Array, literal: string, prefix = false): boolean {
  if (prefix ? bytes.length < literal.length : bytes.length !== literal.length) return false;
  for (let i = 0; i < literal.length; i++) {
    if (bytes[i] !== literal.charCodeAt(i)) return false;
  }
  return true;
}

function hexNibble(byte: number): number {
  if (byte >= 48 && byte <= 57) return byte - 48;
  const lower = byte | 32;
  if (lower >= 97 && lower <= 102) return lower - 87;
  throw new WiredProfileError('Invalid wired BLE manufacturer data.');
}

function profileReply(bytes: Uint8Array): ManufacturerData | 'none' {
  if (matches(bytes, `${profilePrefix}none`)) return 'none';
  if (matches(bytes, `${profilePrefix}busy`)) throw new WiredProfileError('The wired BLE profile is busy. Close the existing BLE link, then try pairing again.');
  if (matches(bytes, `${profilePrefix}error`)) throw new WiredProfileError('The device could not read its wired BLE profile.');
  if (!matches(bytes, profilePrefix, true)) throw new WiredProfileError('Invalid wired BLE profile response.');
  const size = bytes.length - profilePrefix.length;
  if (size < 4 || size % 2) throw new WiredProfileError('Invalid wired BLE manufacturer data.');
  const at = (index: number) => hexNibble(bytes[profilePrefix.length + index]!);
  const companyIdentifier = (at(2) << 12) | (at(3) << 8) | (at(0) << 4) | at(1);
  let dataPrefix = '';
  for (let i = 4; i < size; i++) dataPrefix += hex[at(i)]!;
  return dataPrefix ? { companyIdentifier, dataPrefix } : { companyIdentifier };
}

function parseReply(phase: Exclude<Phase, 'sync'>, line: Uint8Array): Reply {
  switch (phase) {
    case 'profile': return profileReply(line);
    case 'status':
      if (matches(line, 'ble: key configured')) return 'configured';
      if (matches(line, 'ble: key not configured')) return 'unconfigured';
      break;
    case 'arm':
      if (matches(line, initialLine)) return 'initial';
      if (matches(line, replaceLine)) return 'replace';
      if (matches(line, legacyHiddenLine)) {
        // Old boards use this prompt for both first setup and unconditional replacement.
        throw new WiredProfileError('Legacy BLE firmware: no key written. Cancel on the board with Ctrl+C, then use manual key import.');
      }
      break;
    case 'decline':
      if (matches(line, 'ble: key replacement canceled')) return 'canceled';
      break;
    case 'save': if (matches(line, 'ble: configuration saved')) return 'saved'; break;
  }
  throw new WiredProfileError('Unexpected wired BLE pairing response.');
}

/** Exclusive use of a local serial console; never passes its bytes to the terminal. */
export class WiredProfile {
  #operation = false;
  #listening = false;
  #syncSent = false;
  #atPrompt = false;
  #awaitingInput?: 'hidden' | 'replacement';
  #hiddenSince = 0;
  #needsLocalResync = false;
  #disconnected = false;
  #pending?: Pending;
  #failure?: Error;
  #closing?: Promise<void>;
  #line = new Uint8Array(maxLine);
  #length = 0;
  #skipLF = false;
  readonly #closed = new AbortController();
  readonly #onAbort = () => { this.#stop(new WiredProfileError('Wired BLE pairing canceled.')); };

  constructor(private readonly transport: Transport, private readonly signal: AbortSignal) {
    signal.addEventListener('abort', this.#onAbort, { once: true });
    if (signal.aborted) this.#onAbort();
    else if (transport.kind !== 'serial') this.#stop(new WiredProfileError('Wired BLE pairing requires a serial port.'));
    else transport.setDisconnectHandler(() => {
      this.#disconnected = true;
      this.#awaitingInput = undefined;
      this.#stop(new WiredProfileError('Wired BLE pairing port disconnected.'));
    });
  }

  async read(): Promise<{ manufacturerData?: ManufacturerData; configured: boolean }> {
    return this.#run(async () => {
      const profile = await this.#step('profile');
      const configured = await this.#step('status') === 'configured';
      return typeof profile === 'object' ? { manufacturerData: profile, configured } : { configured };
    });
  }

  /** Save the local Profile once initial-only hidden input is open; this session owns the returned key. */
  async provision(saveKey: () => Promise<Uint8Array>): Promise<void> {
    await this.#run(async () => {
      if (await this.#step('status') !== 'unconfigured') throw new WiredProfileError('A BLE key is already configured.');
      const arm = await this.#step('arm');
      if (arm === 'replace') {
        // The earlier status was stale. Answer only the dedicated question, never approve replacement.
        await this.#step('decline');
        throw new WiredProfileError('A BLE key is already configured.');
      }
      if (arm !== 'initial') throw new WiredProfileError('Unexpected wired BLE pairing response.');
      const wire = new Uint8Array(65);
      try {
        const psk = await this.#storeKey(saveKey);
        try {
          if (psk.length !== 32) throw new WiredProfileError('Wired BLE pairing requires a 32-byte key.');
          for (let i = 0; i < psk.length; i++) {
            const value = psk[i]!;
            wire[2 * i] = hex.charCodeAt(value >> 4);
            wire[2 * i + 1] = hex.charCodeAt(value & 15);
          }
        } finally { psk.fill(0); }
        wire[64] = 13;
        if (Date.now() >= this.#hiddenSince + stepMs) throw new WiredProfileError(storageTimeout);
        await this.#step('save', wire);
        this.#needsLocalResync = false;
      } finally {
        wire.fill(0);
      }
    });
  }

  async #storeKey(saveKey: () => Promise<Uint8Array>): Promise<Uint8Array> {
    if (this.#failure) throw this.#failure;
    const expires = this.#hiddenSince + stepMs;
    const timeout = new WiredProfileError(storageTimeout);
    if (Date.now() >= expires) throw timeout;
    let finished = false;
    const save = async () => {
      const key = await saveKey();
      if (finished || this.#failure || Date.now() >= expires) {
        key.fill(0);
        throw this.#failure ?? timeout;
      }
      return key;
    };
    try {
      return await deadline(save(), expires - Date.now(), 'Wired BLE Profile storage');
    } catch (error) {
      if (this.#failure) throw this.#failure;
      if (error === timeout || Date.now() >= expires) throw timeout;
      throw new WiredProfileError('Could not save the encrypted BLE Profile. Check the name and local storage.');
    } finally { finished = true; }
  }

  ensureReady(): void {
    if (this.#failure) throw this.#failure;
    if (!this.#atPrompt) throw new WiredProfileError('No clean wired BLE pairing command boundary.');
  }

  close(): Promise<void> {
    this.#stop(new WiredProfileError('Wired BLE pairing port is closed.'));
    return this.#closing!;
  }

  get needsLocalResync(): boolean { return this.#needsLocalResync; }
  get closedSignal(): AbortSignal { return this.#closed.signal; }

  async #run<T>(work: () => Promise<T>): Promise<T> {
    if (this.#failure) throw this.#failure;
    if (this.#operation) throw new WiredProfileError('A wired BLE pairing operation is already in progress.');
    this.#operation = true;
    try {
      // The firmware's local-only reset does not execute a pending edit.
      if (!this.#listening) await this.#step('sync');
      return await work();
    } catch (cause) {
      const error = cause instanceof WiredProfileError ? cause : new WiredProfileError('Wired BLE pairing failed.');
      this.#stop(error);
      throw error;
    } finally {
      this.#operation = false;
    }
  }

  #step(phase: Phase, wire?: Uint8Array): Promise<Reply | undefined> {
    if (this.#failure) throw this.#failure;
    if (phase === 'save' ? this.#awaitingInput !== 'hidden'
      : phase === 'decline' ? this.#awaitingInput !== 'replacement'
      : phase !== 'sync' && !this.#atPrompt) {
      throw new WiredProfileError('No clean wired BLE pairing command boundary.');
    }
    this.#atPrompt = false;
    return new Promise((resolve, reject) => {
      const pending: Pending = {
        phase, echoSeen: false, readySeen: false, endSeen: false, received: 0,
        writeDone: false,
        timer: setTimeout(() => this.#stop(new WiredProfileError('Wired BLE pairing timed out.')), stepMs),
        resolve, reject,
      };
      this.#pending = pending;
      try {
        if (phase === 'sync') {
          this.#listening = true;
          this.transport.setReceiver((bytes) => this.#receive(bytes));
          if (this.#failure) return;
          this.#syncSent = true;
        }
        const bytes = phase === 'sync' ? Uint8Array.of(0x15)
          : phase === 'save' ? wire! : encoder.encode(`${commands[phase]}\r`);
        // Once the key+CR write starts it may have reached the board, even on failure.
        if (phase === 'save' || phase === 'decline') this.#awaitingInput = undefined;
        this.transport.write(bytes, phase === 'save').then(() => {
          wire?.fill(0);
          pending.writeDone = true;
          this.#complete(pending);
        }, () => {
          wire?.fill(0);
          this.#stop(new WiredProfileError('Wired BLE pairing write failed.'));
        });
      } catch {
        this.#stop(new WiredProfileError('Wired BLE pairing I/O failed.'));
      }
    });
  }

  #receive(bytes: Uint8Array): void {
    if (this.#failure || !this.#syncSent) return;
    try {
      const pending = this.#pending;
      for (const byte of bytes) {
        if (pending && ++pending.received > maxStepBytes) throw new WiredProfileError('Wired BLE pairing response is too large.');
        if (this.#skipLF) {
          this.#skipLF = false;
          if (byte === 10) continue;
        }
        if (!pending || pending.endSeen) throw new WiredProfileError('Unexpected data at the wired BLE pairing boundary.');
        if (byte === 13 || byte === 10) {
          this.#skipLF = byte === 13;
          if (this.#length !== 0) this.#readLine(pending);
          this.#line.fill(0, 0, this.#length);
          this.#length = 0;
        } else {
          if (this.#length === maxLine) throw new WiredProfileError('Wired BLE pairing response line is too long.');
          this.#line[this.#length++] = byte;
          if (pending.phase === 'sync' && !pending.readySeen) continue;
          if (this.#length !== prompt.length && this.#length !== resetPrompt.length) continue;
          const line = this.#line.subarray(0, this.#length);
          if (!matches(line, prompt) && !matches(line, resetPrompt)) continue;
          if (pending.phase !== 'sync' && (pending.phase === 'arm' || pending.reply === undefined)) {
            throw new WiredProfileError('The wired BLE pairing command ended without its response.');
          }
          pending.endSeen = true;
        }
      }
      if (pending) this.#complete(pending);
    } catch (cause) {
      // An unexpected byte may mean the console already left hidden input.
      this.#awaitingInput = undefined;
      this.#stop(cause instanceof WiredProfileError ? cause : new WiredProfileError('Invalid wired BLE pairing response.'));
    }
  }

  #readLine(pending: Pending): void {
    const { phase } = pending;
    const line = this.#line.subarray(0, this.#length);
    if (phase === 'sync') {
      if (pending.readySeen) throw new WiredProfileError('Expected a clean wired BLE pairing prompt after READY.');
      pending.readySeen = matches(line, readyLine);
      return;
    }
    if (pending.reply !== undefined) throw new WiredProfileError('Extra wired BLE pairing response.');
    if (phase !== 'save' && !pending.echoSeen && matches(line, commands[phase])) {
      pending.echoSeen = true;
    } else {
      pending.reply = parseReply(phase, line);
      if (pending.reply === 'replace' && !this.#skipLF) {
        throw new WiredProfileError('Unexpected wired BLE pairing response.');
      }
      if (phase === 'arm') pending.endSeen = true;
    }
  }

  #complete(pending: Pending): void {
    if (this.#pending !== pending || !pending.endSeen || !pending.writeDone) return;
    // Do not send even `n` until the exact confirmation's CRLF is complete.
    if (pending.reply === 'replace' && this.#skipLF) return;
    this.#pending = undefined;
    clearTimeout(pending.timer);
    this.#line.fill(0);
    this.#length = 0;
    this.#awaitingInput = pending.reply === 'initial' ? 'hidden' : pending.reply === 'replace' ? 'replacement' : undefined;
    if (this.#awaitingInput === 'hidden') {
      this.#hiddenSince = Date.now();
      this.#needsLocalResync = true;
    }
    this.#atPrompt = this.#awaitingInput === undefined;
    pending.resolve(pending.reply);
  }

  #stop(error: WiredProfileError): void {
    if (this.#closing) return;
    this.#failure = error;
    // Bound cleanup well inside the board's hidden-input timeout, even if the tab was suspended.
    const cancel = this.#awaitingInput === 'hidden' && Date.now() - this.#hiddenSince < 2 * stepMs;
    this.#awaitingInput = undefined;
    this.#atPrompt = false;
    this.#line.fill(0);
    this.#length = 0;
    this.signal.removeEventListener('abort', this.#onAbort);
    if (this.#pending) {
      clearTimeout(this.#pending.timer);
      this.#pending.reject(error);
      this.#pending = undefined;
    }
    this.#closing = Promise.resolve().then(async () => {
      // Ctrl+C is not a universal shell reset: use it only after a proven arm
      // and before any key bytes could have been sent. Never follow it with CR.
      if (cancel && !this.#disconnected) {
        try { await deadline(this.transport.write(Uint8Array.of(3)), 500, 'Wired BLE cancellation'); } catch { /* close anyway */ }
      }
      try { await deadline(this.transport.close(), 12_000, 'Wired BLE close'); }
      catch { throw new WiredProfileError('Could not close the wired BLE pairing port.'); }
    });
    void this.#closing.catch(() => {});
    this.#closed.abort(error);
  }
}
