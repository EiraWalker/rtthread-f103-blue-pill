import { createHmac, hkdfSync } from 'node:crypto';
import { afterEach, expect, it, vi } from 'vitest';
import { BpmSession } from '../src/session';
import type { Transport } from '../src/transport/transport';

const key = Buffer.from(Array.from({ length: 32 }, (_, i) => i));
const uid = Buffer.from('101112131415161718191a1b', 'hex');
const ns = Buffer.from('303132333435363738393a3b3c3d3e3f', 'hex');
const rawPrompt = Buffer.from('\x1b[0mmsh >');
const air = Buffer.from('@AIR v2 sample\n');
const mac = (secret: Uint8Array, ...parts: Uint8Array[]) => createHmac('sha256', secret).update(Buffer.concat(parts)).digest();
const header = (type: number, length: number) => Buffer.from([0xb7, 1, type, length >> 8, length & 255]);
const packet = (type: number, ...body: Uint8Array[]) => Buffer.concat([header(type, Buffer.concat(body).length), ...body]);
const data = (type: number, seq: bigint, payload: Uint8Array, secret: Uint8Array) => {
  const seqBytes = Buffer.alloc(8);
  seqBytes.writeBigUInt64BE(seq);
  const signed = Buffer.concat([header(type, payload.length + 24), seqBytes, payload]);
  return Buffer.concat([signed, mac(secret, signed).subarray(0, 16)]);
};

class FakeBle implements Transport {
  readonly kind = 'ble';
  readonly label = 'Synthetic Blue Pill';
  readonly id = 'test-only';
  readonly writes: Uint8Array[] = [];
  receiver = (_bytes: Uint8Array): void => {};
  disconnect = (_reason?: Error): void => {};
  onWrite?: (packet: Uint8Array) => Promise<void> | void;
  setReceiver(callback: typeof this.receiver): void { this.receiver = callback; }
  setDisconnectHandler(callback: typeof this.disconnect): void { this.disconnect = callback; }
  async close(): Promise<void> {}
  async write(bytes: Uint8Array): Promise<void> {
    this.writes.push(Uint8Array.from(bytes));
    await this.onWrite?.(bytes);
  }
}

function setup(options: { boardUid?: Buffer; badDone?: boolean; onClientData?: (bytes: Uint8Array) => Promise<void> | void } = {}) {
  const wire = new FakeBle();
  const output = vi.fn<(value: Uint8Array) => void>();
  const invalid = vi.fn<(value: Error) => void>();
  const session = new BpmSession(wire, output, invalid);
  const boardUid = options.boardUid ?? uid;
  let c2s: Uint8Array;
  let s2c: Uint8Array;
  let transcript: Buffer;
  wire.onWrite = (frame) => {
    if (frame[2] === 1) {
      const nc = frame.subarray(5);
      transcript = Buffer.concat([Buffer.from('BPM1\x01'), boardUid, nc, ns]);
      const derive = (dir: string) => new Uint8Array(hkdfSync('sha256', key, Buffer.concat([nc, ns]),
        Buffer.concat([transcript, Buffer.from(dir)]), 32));
      c2s = derive('c2s');
      s2c = derive('s2c');
      const challenge = packet(2, boardUid, ns, mac(key, Buffer.from('server'), transcript));
      const first = Buffer.concat([air, challenge.subarray(0, 2)]);
      wire.receiver(first);
      wire.receiver(challenge.subarray(2));
    } else if (frame[2] === 3) {
      expect(Buffer.from(frame.subarray(5))).toEqual(mac(key, Buffer.from('client'), transcript));
      const finished = mac(s2c, Buffer.from('finished'), transcript);
      if (options.badDone) finished[0] = finished[0]! ^ 1;
      wire.receiver(Buffer.concat([packet(4, finished), air, data(0x11, 1n, rawPrompt, s2c)]));
    } else {
      return options.onClientData?.(frame);
    }
  };
  return {
    wire, session, output, invalid,
    c2s: (seq: bigint, payload: Uint8Array) => data(0x10, seq, payload, c2s),
    s2c: (seq: bigint, payload: Uint8Array) => data(0x11, seq, payload, s2c),
  };
}

afterEach(() => vi.useRealTimers());

it('authenticates a fragmented CHALLENGE and delivers coalesced DONE and native prompt in order', async () => {
  const { wire, session, output, invalid } = setup();
  try {
    await expect(session.send(Uint8Array.of(0x03))).rejects.toThrow(/authenticated/i);
    expect(wire.writes).toHaveLength(0);
    await expect(session.authenticate(key, uid.toString('hex').toUpperCase())).resolves.toBe(uid.toString('hex'));
    await vi.waitFor(() => expect(output.mock.calls).toEqual([[Uint8Array.from(rawPrompt)]]));
    expect(invalid).not.toHaveBeenCalled();
  } finally {
    session.dispose();
  }
});

it.each([undefined, '0'.repeat(24)])('accepts a verified zero UID when bound to %s', async (expected) => {
  const { session } = setup({ boardUid: Buffer.alloc(12) });
  try {
    await expect(session.authenticate(key, expected)).resolves.toBe('0'.repeat(24));
  } finally {
    session.dispose();
  }
});

it('rejects a valid zero UID bound to a different board without sending PROOF', async () => {
  const { session, wire, output } = setup({ boardUid: Buffer.alloc(12) });
  try {
    await expect(session.authenticate(key, uid.toString('hex'))).rejects.toThrow(/board UID/i);
    expect(wire.writes.map((p) => p[2])).toEqual([1]);
    expect(output).not.toHaveBeenCalled();
  } finally {
    session.dispose();
  }
});

it('never delivers a coalesced native prompt when DONE verification fails', async () => {
  const { session, invalid, output } = setup({ badDone: true });
  try {
    await expect(session.authenticate(key)).rejects.toThrow(/DONE proof/i);
    await vi.waitFor(() => expect(invalid).toHaveBeenCalledTimes(1));
    expect(output).not.toHaveBeenCalled();
  } finally {
    session.dispose();
  }
});

it('rejects an authenticated replay without delivering it or later queued data', async () => {
  const { session, wire, s2c, output, invalid } = setup();
  try {
    await session.authenticate(key);
    await vi.waitFor(() => expect(output).toHaveBeenCalledTimes(1));
    const valid = s2c(2n, Buffer.from('valid'));
    wire.receiver(Buffer.concat([valid, valid, s2c(3n, Buffer.from('after replay'))]));
    await vi.waitFor(() => expect(invalid).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      message: 'Unexpected BPM1 server sequence',
    })));
    expect(output.mock.calls).toEqual([[Uint8Array.from(rawPrompt)], [new TextEncoder().encode('valid')]]);
  } finally {
    session.dispose();
  }
});

it('chunks long input and serializes concurrent sends without interleaving sequence numbers', async () => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  const { session, wire, c2s } = setup({ onClientData: () => gate });
  try {
    await session.authenticate(key);
    const long = Uint8Array.from({ length: 65 }, (_, i) => i);
    const work = Promise.all([session.send(long), session.send(Uint8Array.of(0x03))]);
    const complete = expect(work).resolves.toEqual([undefined, undefined]);
    await vi.waitFor(() => expect(wire.writes.map((p) => p[2])).toEqual([1, 3, 0x10]));
    release();
    await complete;
    expect(wire.writes.slice(2).map((p) => Buffer.from(p))).toEqual([
      c2s(1n, long.subarray(0, 64)), c2s(2n, long.subarray(64)), c2s(3n, Uint8Array.of(0x03)),
    ]);
  } finally {
    release();
    session.dispose();
  }
});

it('sends a paste up to the router limit without dropping the BLE session', async () => {
  const { session, wire } = setup();
  try {
    await session.authenticate(key);
    await expect(session.send(new Uint8Array(32 * 1024))).resolves.toBeUndefined();
    expect(wire.writes).toHaveLength(2 + 32 * 1024 / 64);
    await expect(session.send(Uint8Array.of(3))).resolves.toBeUndefined();
  } finally {
    session.dispose();
  }
});

it('invalidates and rejects pending writes after a transport write failure', async () => {
  let transportBuffer: Uint8Array | undefined;
  const { session, wire, invalid } = setup({ onClientData: (frame) => {
    transportBuffer = frame;
    throw new Error('Synthetic failure');
  } });
  try {
    await session.authenticate(key);
    const outcome = await Promise.allSettled([session.send(new Uint8Array(65)), session.send(Uint8Array.of(2))]);
    expect(outcome).toEqual(outcome.map(() => ({ status: 'rejected', reason: expect.objectContaining({
      message: 'BPM1 transport write failed',
    }) })));
    expect(wire.writes.map((p) => p[2])).toEqual([1, 3, 0x10]);
    expect(transportBuffer).toEqual(new Uint8Array(wire.writes[2]!.length));
    await vi.waitFor(() => expect(invalid).toHaveBeenCalledTimes(1));
  } finally {
    session.dispose();
  }
});

it('ignores stale notifications and write completions after disconnect', async () => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  const { session, wire, s2c, output, invalid } = setup({ onClientData: () => gate });
  try {
    await session.authenticate(key);
    await vi.waitFor(() => expect(output).toHaveBeenCalledTimes(1));
    const sent = expect(session.send(new Uint8Array(65))).rejects.toThrow('Synthetic disconnect');
    const staleReceiver = wire.receiver;
    const staleDisconnect = wire.disconnect;
    await vi.waitFor(() => expect(wire.writes).toHaveLength(3));
    const valid = s2c(2n, Buffer.from('not delivered'));
    staleReceiver(valid); // Starts asynchronous HMAC verification in the old session.
    staleDisconnect(new Error('Synthetic disconnect'));
    await sent;
    release();
    staleReceiver(valid);
    staleDisconnect(new Error('stale'));
    await expect(session.send(Uint8Array.of(3))).rejects.toThrow('Synthetic disconnect');
    expect(wire.writes).toHaveLength(3);
    expect(invalid).toHaveBeenCalledTimes(1);
    expect(output).toHaveBeenCalledTimes(1);
  } finally {
    release();
    session.dispose();
  }
});

it('uses a single handshake deadline even if a transport write does not settle', async () => {
  vi.useFakeTimers();
  const wire = new FakeBle();
  const invalid = vi.fn();
  wire.onWrite = () => new Promise<void>(() => {});
  const session = new BpmSession(wire, vi.fn(), invalid);
  try {
    const failed = expect(session.authenticate(key)).rejects.toThrow(/handshake timed out/i);
    await vi.advanceTimersByTimeAsync(5_000);
    await failed;
    expect(invalid).toHaveBeenCalledTimes(1);
    expect(vi.getTimerCount()).toBe(0);
  } finally {
    session.dispose();
  }
});

it('expires an incomplete record, but has no idle session timer', async () => {
  const { session, wire, output, s2c, invalid } = setup();
  try {
    await session.authenticate(key);
    await vi.waitFor(() => expect(output).toHaveBeenCalledTimes(1));
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] });
    await vi.advanceTimersByTimeAsync(600_000);
    expect(invalid).not.toHaveBeenCalled();
    await expect(session.send(Uint8Array.of(0x03))).resolves.toBeUndefined();
    const a = s2c(2n, Buffer.from('a'));
    const b = s2c(3n, Buffer.from('b'));
    wire.receiver(a.subarray(0, 4));
    await vi.advanceTimersByTimeAsync(1_500);
    wire.receiver(Buffer.concat([a.subarray(4), b.subarray(0, 4)]));
    await vi.advanceTimersByTimeAsync(600);
    expect(invalid).not.toHaveBeenCalled();
    wire.receiver(b.subarray(4, 6)); // Dribbling more of the same record must not extend the deadline.
    await vi.advanceTimersByTimeAsync(1_400);
    expect(invalid).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ message: 'Incomplete FFE2 record timed out' }));
    wire.receiver(b.subarray(6));
    expect(output.mock.calls).not.toContainEqual([Uint8Array.of(0x62)]);
  } finally {
    session.dispose();
  }
});
