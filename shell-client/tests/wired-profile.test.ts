import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Transport } from '../src/transport/transport';
import { WiredProfile } from '../src/wired-profile';

const ascii = new TextEncoder();
const text = new TextDecoder();
const prompt = 'msh >';
const ready = `\r\n@PROFILE1 READY\r\n\r\n${prompt}`;
const arm = 'ble: enter 64 hex digits for initial PSK, then Enter (hidden); Ctrl+C cancels';
const legacyArm = 'ble: enter 64 hex digits, then Enter (hidden); Ctrl+C cancels';
const replace = 'ble: replace existing key? (y/n)';
const canceled = 'ble: key replacement canceled';
const unconfigured = 'ble: key not configured';
const configured = 'ble: key configured';
const saved = 'ble: configuration saved';

function fixture(early: string | null = `\r\n${prompt}`, autoReady = true) {
  const abort = new AbortController();
  let receive: (bytes: Uint8Array) => void = () => {};
  let disconnect: (reason?: Error) => void = () => {};
  const write = vi.fn(async (_bytes: Uint8Array) => {});
  const close = vi.fn(async () => {});
  const emit = (...parts: string[]) => { for (const part of parts) receive(ascii.encode(part)); };
  const transport: Transport = {
    kind: 'serial', label: 'Fake serial port', id: 'fixture', close,
    write(bytes) {
      const result = write(bytes);
      if (autoReady && bytes.length === 1 && bytes[0] === 0x15) emit(ready);
      return result;
    },
    setReceiver(callback) { receive = callback; if (early !== null) emit(early); },
    setDisconnectHandler(callback) { disconnect = callback; },
  };
  return {
    link: new WiredProfile(transport, abort.signal), abort, emit, write, close,
    disconnect: (reason?: Error) => disconnect(reason),
    writes: () => write.mock.calls.slice(1).map(([bytes]) => text.decode(bytes)),
  };
}

async function flush(): Promise<void> { await vi.advanceTimersByTimeAsync(0); }

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe('wired profile', () => {
  it('reads fragmented manufacturer data and status only across clean native prompts', async () => {
    const serial = fixture('\r\nms', false);
    const result = serial.link.read();
    await flush();
    expect(serial.writes()).toEqual([]);
    serial.emit('h >');
    await flush();
    expect(serial.writes()).toEqual([]);
    expect(serial.write.mock.calls[0]?.[0]).toEqual(Uint8Array.of(0x15));
    serial.emit('\r\n@PRO', 'FILE1 READY\r', '\n\r\n\x1b[0mms', 'h >');
    await flush();
    expect(serial.writes()).toEqual(['ble profile\r']);
    serial.emit('ble pro', 'file\r', '\n@PRO', 'FILE1 MFG 3412Ab', 'Cd\r', '\nmsh ');
    await flush();
    expect(serial.writes()).toEqual(['ble profile\r']);
    serial.emit('>');
    await flush();
    expect(serial.writes()).toEqual(['ble profile\r', 'ble key status\r']);
    serial.emit('ble key status\r\nble: key conf', 'igured\n', 'msh >');
    await expect(result).resolves.toEqual({ manufacturerData: { companyIdentifier: 0x1234, dataPrefix: 'abcd' }, configured: true });
    await serial.link.close();
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['@PROFILE1 MFG none', { configured: false }],
    ['@PROFILE1 MFG 3412', { configured: false, manufacturerData: { companyIdentifier: 0x1234 } }],
    [`@PROFILE1 MFG fFfF${'A0'.repeat(252)}`, {
      configured: false, manufacturerData: { companyIdentifier: 0xffff, dataPrefix: 'a0'.repeat(252) },
    }],
  ])('accepts none and both manufacturer-data size boundaries (%#)', async (reply, expected) => {
    const serial = fixture();
    const result = serial.link.read();
    await flush();
    serial.emit(`${reply}\r${prompt}`);
    await flush();
    serial.emit(`${unconfigured}\r${prompt}`);
    await expect(result).resolves.toEqual(expected);
    await serial.link.close();
  });

  it.each([
    '@PROFILE1 MFG busy', '@PROFILE1 MFG error', '@PROFILE1 none', '@PROFILE1 MFG 12', '@PROFILE1 MFG 12345',
    '@PROFILE1 MFG 12@4', '@PROFILE1 MFG 1234`0', '@PROFILE1 MFG 1234 55',
    `@PROFILE1 MFG ${'ff'.repeat(255)}`, `@PROFILE1 MFG none\n@PROFILE1 MFG 3412`,
    'log: @PROFILE1 MFG 3412', '@PROFILE1 MFG 3412\x00',
  ])('rejects invalid or unavailable profile records without requesting status (%#)', async (reply) => {
    const serial = fixture();
    const result = expect(serial.link.read()).rejects.toThrow(/wired BLE/i);
    await flush();
    serial.emit(`${reply}\n${prompt}`);
    await vi.advanceTimersByTimeAsync(10_000);
    await result;
    expect(serial.writes()).toEqual(['ble profile\r']);
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it.each([`log: ${prompt}`, `${prompt}ble key erase`, ready, null])(
    'does not send input without a new READY marker followed by a clean prompt (%#)', async (initial) => {
      const serial = fixture(initial, false);
      const result = expect(serial.link.read()).rejects.toThrow(/wired BLE/i);
      await vi.advanceTimersByTimeAsync(10_000);
      await result;
      expect(serial.writes()).toEqual([]);
      expect(serial.close).toHaveBeenCalledTimes(1);
    },
  );

  it('bounds startup chatter even when every line is short', async () => {
    const serial = fixture(null, false);
    const result = expect(serial.link.read()).rejects.toThrow(/too large/);
    serial.emit('noise\n'.repeat(800), `\n${prompt}`);
    await result;
    expect(serial.writes()).toEqual([]);
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it('will not arm on an exact unconfigured line alone, or on an extended status line', async () => {
    for (const response of [`${unconfigured}\n`, `${unconfigured} (unexpected)\n${prompt}`]) {
      const serial = fixture();
      const result = expect(serial.link.provision(async () => new Uint8Array(32))).rejects.toThrow(/wired BLE/i);
      await flush();
      serial.emit(response);
      await vi.advanceTimersByTimeAsync(10_000);
      await result;
      expect(serial.writes()).toEqual(['ble key status\r']);
    }
  });

  it('rechecks status and will not overwrite an already configured key', async () => {
    const serial = fixture();
    const profile = serial.link.read();
    await flush();
    serial.emit(`@PROFILE1 MFG none\r\n${prompt}`);
    await flush();
    serial.emit(`${unconfigured}\r\n${prompt}`);
    await expect(profile).resolves.toEqual({ configured: false });
    const result = expect(serial.link.provision(async () => new Uint8Array(32))).rejects.toThrow(/already configured/);
    await flush();
    serial.emit(`${configured}\r\n${prompt}`);
    await result;
    expect(serial.writes()).toEqual(['ble profile\r', 'ble key status\r', 'ble key status\r']);
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it('closes on the legacy hidden prompt without persisting or writing any candidate key bytes', async () => {
    const serial = fixture();
    const save = vi.fn(async () => new Uint8Array(32));
    const result = serial.link.provision(save);
    void result.catch(() => {});
    await flush();
    serial.emit(`${unconfigured}\r\n${prompt}`);
    await flush();
    serial.emit(`ble key set\r\n${legacyArm.slice(0, -4)}`, `${legacyArm.slice(-4)}\r\n`);
    await flush();
    expect(save).not.toHaveBeenCalled();
    expect(serial.writes()).toEqual(['ble key status\r', 'ble key set\r']);
    await expect(result).rejects.toThrow(/Cancel on the board with Ctrl\+C.*import/i);
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it('persists only after arming and sends one wiped wire copy only after persistence', async () => {
    const serial = fixture();
    const key = Uint8Array.from({ length: 32 }, (_, i) => i + 0xa0);
    const expected = `${Array.from(key, (byte) => byte.toString(16)).join('')}\r`;
    let finishStorage!: (key: Uint8Array) => void;
    const save = vi.fn(() => new Promise<Uint8Array>((resolve) => { finishStorage = resolve; }));
    const transmissions: Uint8Array[] = [];
    serial.write.mockImplementation(async (bytes) => { transmissions.push(bytes.slice()); });
    const result = serial.link.provision(save);
    await flush();
    serial.emit(`${unconfigured}\r\n${prompt}`);
    await flush();
    serial.emit(`ble key set\r\n${arm.slice(0, -2)}`, arm.slice(-2));
    await flush();
    expect(serial.writes()).toEqual(['ble key status\r', 'ble key set\r']);
    expect(save).not.toHaveBeenCalled();
    serial.emit('\r');
    await flush();
    expect(save).toHaveBeenCalledTimes(1);
    expect(transmissions).toHaveLength(3);
    finishStorage(key);
    await flush();
    expect(transmissions).toHaveLength(4);
    expect(text.decode(transmissions[3])).toBe(expected);
    expect(key).toEqual(new Uint8Array(32));
    expect(serial.write.mock.calls[3]?.[0]).toEqual(new Uint8Array(65));
    serial.emit('\nble: config', 'uration saved\n', prompt);
    await expect(result).resolves.toBeUndefined();
    await serial.link.close();
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it('declines a raced replacement after the full question and waits for cancellation and the prompt', async () => {
    const serial = fixture();
    const save = vi.fn(async () => new Uint8Array(32).fill(0xb7));
    const provision = serial.link.provision(save);
    const result = expect(provision).rejects.toThrow('A BLE key is already configured.');
    const settled = vi.fn();
    void provision.then(settled, settled);
    await flush();
    serial.emit(`${unconfigured}\r\n${prompt}`);
    await flush();
    const writes = ['ble key status\r', 'ble key set\r'];
    serial.emit(`ble key set\r\n${replace.slice(0, -1)}`, ')\r');
    await flush();
    expect(serial.writes()).toEqual(writes);
    serial.emit('\n');
    await flush();
    expect(serial.writes()).toEqual([...writes, 'n\r']);
    serial.emit('n\r\n', `${canceled}\r\nms`);
    await flush();
    expect(settled).not.toHaveBeenCalled();
    expect(serial.close).not.toHaveBeenCalled();
    serial.emit('h >');
    await result;
    await serial.link.close();
    expect(serial.writes()).toEqual([...writes, 'n\r']);
    expect(save).not.toHaveBeenCalled();
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it.each([null, `${arm} extra\r\n`, `${arm}\r\n${prompt}`, `ble: rejected\r\n${prompt}`,
    `${replace} extra\r\n`, `${replace}\n`, `${replace}\r`, `${replace}\r\n${prompt}`])(
    'sends no input after an invalid key-set response (%#)', async (response) => {
      const serial = fixture();
      const result = expect(serial.link.provision(async () => new Uint8Array(32))).rejects.toThrow(/wired BLE/i);
      await flush();
      serial.emit(`${unconfigured}\r\n${prompt}`);
      await flush();
      if (response !== null) serial.emit(response);
      await vi.advanceTimersByTimeAsync(10_000);
      await result;
      expect(serial.writes()).toEqual(['ble key status\r', 'ble key set\r']);
      expect(serial.close).toHaveBeenCalledTimes(1);
    },
  );

  it('does not decline a replacement if the key-set command is still writing when the link disconnects', async () => {
    const serial = fixture();
    serial.write.mockImplementation((bytes) => text.decode(bytes) === 'ble key set\r'
      ? new Promise(() => {}) : Promise.resolve());
    const result = expect(serial.link.provision(async () => new Uint8Array(32))).rejects.toThrow('Wired BLE pairing port disconnected.');
    await flush();
    serial.emit(`${unconfigured}\r\n${prompt}`);
    await flush();
    serial.emit(`${replace}\r\n`);
    await flush();
    expect(serial.writes()).toEqual(['ble key status\r', 'ble key set\r']);
    serial.disconnect();
    await result;
    await serial.link.close();
    expect(serial.writes()).toEqual(['ble key status\r', 'ble key set\r']);
  });

  it.each([
    [`${arm}\r\n`, 'Unexpected wired BLE pairing response.'],
    [prompt, 'The wired BLE pairing command ended without its response.'],
  ])('closes without sending a key if decline has no cancellation acknowledgment (%#)', async (response, message) => {
    const serial = fixture();
    const result = expect(serial.link.provision(async () => new Uint8Array(32))).rejects.toThrow(message);
    await flush();
    serial.emit(`${unconfigured}\r\n${prompt}`);
    await flush();
    serial.emit(`${replace}\r\n`);
    await flush();
    serial.emit(response);
    await result;
    await serial.link.close();
    expect(serial.writes()).toEqual(['ble key status\r', 'ble key set\r', 'n\r']);
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it('sends only Ctrl+C when canceled at a proven arm before dispatching a key', async () => {
    const serial = fixture();
    const result = expect(serial.link.provision(async () => new Uint8Array(32))).rejects.toThrow(/canceled/);
    await flush();
    serial.emit(`${unconfigured}\r\n${prompt}`);
    await flush();
    serial.emit(`${arm}\r\n`);
    serial.abort.abort(new Error('private abort detail'));
    await result;
    await serial.link.close();
    expect(serial.writes()).toEqual(['ble key status\r', 'ble key set\r', '\x03']);
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it('cancels hidden input on local storage error without showing the error detail', async () => {
    const serial = fixture();
    const save = async () => { throw new Error('private storage detail'); };
    const result = expect(serial.link.provision(save)).rejects.toThrow('Could not save the encrypted BLE Profile.');
    await flush();
    serial.emit(`${unconfigured}\r\n${prompt}`);
    await flush();
    serial.emit(`${arm}\r\n`);
    await result;
    await serial.link.close();
    expect(serial.writes()).toEqual(['ble key status\r', 'ble key set\r', '\x03']);
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it('cancels hidden input when local storage stalls and wipes any late key without sending it', async () => {
    const serial = fixture();
    let finishStorage!: (key: Uint8Array) => void;
    const save = () => new Promise<Uint8Array>((resolve) => { finishStorage = resolve; });
    const result = expect(serial.link.provision(save)).rejects.toThrow('Saving the encrypted BLE Profile timed out.');
    await flush();
    serial.emit(`${unconfigured}\r\n${prompt}`);
    await flush();
    serial.emit(`${arm}\r\n`);
    await vi.advanceTimersByTimeAsync(5_000);
    await result;
    await serial.link.close();
    const key = new Uint8Array(32).fill(0xa2);
    finishStorage(key);
    await flush();
    expect(key).toEqual(new Uint8Array(32));
    expect(serial.writes()).toEqual(['ble key status\r', 'ble key set\r', '\x03']);
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it('wipes an inflight secret on timeout without sending any more input', async () => {
    const serial = fixture();
    serial.write.mockImplementation((bytes) => bytes.length === 65 ? new Promise(() => {}) : Promise.resolve());
    const result = expect(serial.link.provision(async () => new Uint8Array(32).fill(0xc5))).rejects.toThrow(/timed out/i);
    await flush();
    serial.emit(`${unconfigured}\r\n${prompt}`);
    await flush();
    serial.emit(`${arm}\r\n`);
    await flush();
    const wire = serial.write.mock.calls[3]?.[0];
    expect(wire?.[64]).toBe(13);
    await vi.advanceTimersByTimeAsync(10_000);
    await result;
    expect(wire).toEqual(new Uint8Array(65));
    expect(serial.write).toHaveBeenCalledTimes(4);
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it('rejects a forged saved prefix without using or reporting any of the reply text', async () => {
    const serial = fixture();
    const result = expect(serial.link.provision(async () => new Uint8Array(32))).rejects.toThrow('Unexpected wired BLE pairing response.');
    await flush();
    serial.emit(`${unconfigured}\r\n${prompt}`);
    await flush();
    serial.emit(`${arm}\r\n`);
    await flush();
    serial.emit(`${saved} unexpected-text\r\n${prompt}`);
    await result;
    expect(serial.write).toHaveBeenCalledTimes(4);
    expect(serial.close).toHaveBeenCalledTimes(1);
  });

  it('settles a stalled read-only write immediately on disconnect and redacts the cause', async () => {
    const serial = fixture();
    serial.write.mockImplementation((bytes) => bytes[0] === 0x15 ? Promise.resolve() : new Promise(() => {}));
    const result = expect(serial.link.read()).rejects.toThrow('Wired BLE pairing port disconnected.');
    await flush();
    serial.disconnect(new Error('private transport detail'));
    await result;
    await serial.link.close();
    expect(serial.writes()).toEqual(['ble profile\r']);
    expect(serial.close).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  });
});
