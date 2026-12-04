import { createServer, createConnection } from 'node:net';
import type { Socket } from 'node:net';
import { once } from 'node:events';
import { createHmac, hkdfSync } from 'node:crypto';
import { afterEach, expect, it, vi } from 'vitest';
import { BpmSession } from '../src/session';
import { openAndroidTcp, tcpEndpoint } from '../src/transport/tcp-android';
import type { TcpSocketPlugin } from '../src/transport/tcp-android';
import type { Transport } from '../src/transport/transport';

// Same independent fixtures as tests/ble-auth/protocol_vectors.py. The peer
// doesn't import the client codec, and sees only the bytes from a real socket.
const hello = Buffer.from('b701010010202122232425262728292a2b2c2d2e2f', 'hex');
const challenge = Buffer.from('b70102003c101112131415161718191a1b303132333435363738393a3b3c3d3e3f4ac63301db4d55a14b6d30d54c3caa0766beec9a898e6a0f9ab4eb5bf1cc3dec', 'hex');
const proof = Buffer.from('b701030020f06128464cb213764acd45c9e6a7ca9cb52cae54d349487ec29d0583f74fe208', 'hex');
const done = Buffer.from('b7010400207599c0e172e26efa729bb0b78ed71e25362afc188e067c5622d590b0d9455311', 'hex');
const c2s = Buffer.from('b701100019000000000000000158750a0854637fe9eed36a8b11cbd49bd6', 'hex');
const s2c2 = Buffer.from('b70111001900000000000000025935e146a555b445bc721faf75734cfd66', 'hex');
const uid = '101112131415161718191a1b';
const key = Uint8Array.from({ length: 32 }, (_, i) => i);

// Independent board-side DATA generation, with a server key derived by Node
// from the published fixture's PSK, nonces and transcript.
const nc = hello.subarray(5), ns = challenge.subarray(17, 33);
const transcript = Buffer.concat([Buffer.from('BPM1\x01'), Buffer.from(uid, 'hex'), nc, ns]);
const serverKey = Buffer.from(hkdfSync('sha256', key, Buffer.concat([nc, ns]),
  Buffer.concat([transcript, Buffer.from('s2c')]), 32));
const prompt = Buffer.from('msh >');
const signedPrompt = Buffer.concat([Buffer.from('b70111001d0000000000000001', 'hex'), prompt]);
const s2c1 = Buffer.concat([signedPrompt, createHmac('sha256', serverKey).update(signedPrompt).digest().subarray(0, 16)]);

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

function socketPlugin(): TcpSocketPlugin {
  const sockets = new Map<string, { socket: Socket; reader: AsyncIterator<Buffer>; buffered: Buffer }>();
  return {
    async open({ id, host, port }) {
      const socket = createConnection({ host, port });
      sockets.set(id, { socket, reader: socket[Symbol.asyncIterator](), buffered: Buffer.alloc(0) });
      await once(socket, 'connect');
    },
    async read({ id }) {
      const state = sockets.get(id)!;
      if (!state.buffered.length) {
        const { value, done } = await state.reader.next();
        if (done) return { data: null };
        state.buffered = value;
      }
      // Force a fragmented telemetry prefix; subsequent chunks may contain
      // several complete records in a single read.
      const size = state.buffered[0] === 0x40 ? 2 : 4096;
      const part = state.buffered.subarray(0, size);
      state.buffered = state.buffered.subarray(size);
      return { data: part.toString('base64') };
    },
    write({ id, data }) {
      return new Promise((resolve, reject) => {
        sockets.get(id)!.socket.write(Buffer.from(data, 'base64'), (error) => error ? reject(error) : resolve());
      });
    },
    async close({ id }) { sockets.get(id)?.socket.destroy(); sockets.delete(id); },
  };
}

async function withPeer(
  handle: (socket: Socket) => Promise<void>,
  run: (transport: Transport) => Promise<void>,
) {
  let finished!: Promise<void>;
  const sockets = new Set<Socket>();
  const server = createServer((socket) => {
    sockets.add(socket);
    finished = handle(socket);
    void finished.catch(() => socket.destroy());
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  let client: Transport | undefined;
  try {
    const address = server.address();
    if (!address || typeof address === 'string') throw new Error('Expected TCP test address');
    client = await openAndroidTcp(tcpEndpoint(address.address, String(address.port)), undefined, socketPlugin());
    await run(client);
    await finished;
  } finally {
    await client?.close();
    for (const socket of sockets) socket.destroy();
    await new Promise<void>((resolve) => { server.close(() => resolve()); });
  }
}

function wireReader(peer: Socket) {
  const source: AsyncIterator<Buffer> = peer[Symbol.asyncIterator]();
  let bytes = Buffer.alloc(0);
  return async (size: number) => {
    while (bytes.length < size) {
      const { value, done } = await source.next();
      if (done) throw new Error('Premature client EOF');
      bytes = Buffer.concat([bytes, value]);
    }
    const result = bytes.subarray(0, size);
    bytes = bytes.subarray(size);
    return result;
  };
}

it('runs the independent BPM1 vector across TCP, with fragmented and coalesced telemetry and final DATA before EOF', async () => {
  vi.spyOn(globalThis.crypto, 'getRandomValues').mockImplementation((out) => {
    (out as Uint8Array).set(nc);
    return out;
  });
  await withPeer(async (peer) => {
    const read = wireReader(peer);
    expect(await read(hello.length)).toEqual(hello);
    peer.write(Buffer.concat([Buffer.from('@AIR split\r\n'), challenge]));
    expect(await read(proof.length)).toEqual(proof);
    peer.write(Buffer.concat([done, Buffer.from('@AIR mixed\n'), s2c1]));
    expect(await read(c2s.length)).toEqual(c2s);
    peer.end(Buffer.concat([Buffer.from('@AIR last\n'), s2c2]));
  }, async (transport) => {
    const order: string[] = [];
    const invalid = vi.fn((error: Error) => order.push(error.message));
    const session = new BpmSession(transport, (bytes) => { order.push(Buffer.from(bytes).toString()); }, invalid);
    try {
      await expect(session.authenticate(key, uid)).resolves.toBe(uid);
      await vi.waitFor(() => expect(order).toEqual(['msh >']));
      await session.send(Uint8Array.of(0x58));
      await vi.waitFor(() => expect(order).toEqual(['msh >', 'Y', 'TCP peer closed the connection']));
      expect(invalid).toHaveBeenCalledTimes(1);
      await expect(session.send(Uint8Array.of(3))).rejects.toThrow(/TCP peer closed/);
    } finally { session.dispose(); }
  });
});

it('verifies a single bridge read of 129 coalesced minimum-size DATA frames before EOF', async () => {
  vi.spyOn(globalThis.crypto, 'getRandomValues').mockImplementation((out) => {
    (out as Uint8Array).set(nc);
    return out;
  });
  const payloads = Uint8Array.from({ length: 129 }, (_, index) => index);
  const burst = Buffer.concat(Array.from(payloads, (byte, index) => {
    const signed = Buffer.from('b701110019000000000000000000', 'hex');
    signed.writeBigUInt64BE(BigInt(index + 1), 5);
    signed[13] = byte;
    return Buffer.concat([signed, createHmac('sha256', serverKey).update(signed).digest().subarray(0, 16)]);
  }));
  expect(burst).toHaveLength(3870);
  const chunks: Buffer[] = [];
  let peerFinished = false;
  let waiting: ((data: { data: string | null }) => void) | undefined;
  const native: TcpSocketPlugin = {
    async open() {}, async close() {},
    async write({ data }) {
      const wire = Buffer.from(data, 'base64');
      if (wire.equals(hello)) chunks.push(challenge);
      else if (wire.equals(proof)) { chunks.push(done, burst); peerFinished = true; }
      else throw new Error('Unexpected frame at the socket bridge');
      if (waiting) {
        const first = chunks.shift()!;
        waiting({ data: first.toString('base64') });
        waiting = undefined;
      }
    },
    async read() {
      const bytes = chunks.shift();
      if (bytes) return { data: bytes.toString('base64') };
      if (peerFinished) return { data: null };
      return new Promise((resolve) => { waiting = resolve; });
    },
  };
  const invalid = vi.fn();
  const output: number[] = [];
  const transport = await openAndroidTcp(tcpEndpoint('127.0.0.1', '2324'), undefined, native);
  const session = new BpmSession(transport, (bytes) => { output.push(...bytes); }, invalid);
  try {
    await session.authenticate(key, uid);
    await vi.waitFor(() => expect(invalid).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      message: 'TCP peer closed the connection',
    })));
    expect(Uint8Array.from(output)).toEqual(payloads);
  } finally { session.dispose(); await transport.close(); }
});

it.each(['tag', 'sequence'])('closes TCP without delivering a DATA frame with a bad %s', async (defect) => {
  vi.spyOn(globalThis.crypto, 'getRandomValues').mockImplementation((out) => {
    (out as Uint8Array).set(nc);
    return out;
  });
  const badTag = Buffer.from(s2c1);
  badTag[badTag.length - 1] ^= 1;
  await withPeer(async (peer) => {
    const read = wireReader(peer);
    expect(await read(hello.length)).toEqual(hello);
    peer.write(challenge);
    expect(await read(proof.length)).toEqual(proof);
    peer.end(Buffer.concat([done, defect === 'tag' ? badTag : s2c2]));
  }, async (transport) => {
    const invalid = vi.fn();
    const output = vi.fn();
    const session = new BpmSession(transport, output, invalid);
    try {
      await session.authenticate(key, uid);
      await vi.waitFor(() => expect(invalid).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
        message: expect.stringMatching(defect === 'tag' ? /tag mismatch/ : /server sequence/),
      })));
      expect(output).not.toHaveBeenCalled();
      await expect(session.send(Uint8Array.of(3))).rejects.toThrow();
    } finally { session.dispose(); }
  });
});

it.each(['wrong PSK', 'wrong UID'])('does not transmit a proof or shell input with %s', async (failure) => {
  vi.spyOn(globalThis.crypto, 'getRandomValues').mockImplementation((out) => {
    (out as Uint8Array).set(nc);
    return out;
  });
  const received: Buffer[] = [];
  await withPeer(async (peer) => {
    for await (const bytes of peer) {
      received.push(bytes);
      if (Buffer.concat(received).length === hello.length) peer.write(challenge);
    }
  }, async (transport) => {
    const output = vi.fn();
    const session = new BpmSession(transport, output, () => { void transport.close(); });
    try {
      const psk = failure === 'wrong PSK' ? Uint8Array.from(key, (b) => b ^ 1) : key;
      const boundUid = failure === 'wrong UID' ? 'ffeeddccbbaa998877665544' : uid;
      await expect(session.authenticate(psk, boundUid)).rejects.toThrow(failure === 'wrong UID' ? /UID/ : /proof mismatch/);
      await expect(session.send(Uint8Array.of(3))).rejects.toThrow();
      expect(output).not.toHaveBeenCalled();
      await transport.close();
    } finally { session.dispose(); }
  });
  expect(Buffer.concat(received)).toEqual(hello);
});

it('cancels a pending open, and late completion or old close cannot target a replacement connection', async () => {
  let finishOpen!: () => void;
  const firstOpen = new Promise<void>((resolve) => { finishOpen = resolve; });
  const native = {
    open: vi.fn<TcpSocketPlugin['open']>().mockReturnValueOnce(firstOpen).mockResolvedValue(undefined),
    read: vi.fn<TcpSocketPlugin['read']>().mockImplementation(() => new Promise(() => {})),
    write: vi.fn<TcpSocketPlugin['write']>().mockResolvedValue(undefined),
    close: vi.fn<TcpSocketPlugin['close']>().mockResolvedValue(undefined),
  };
  const endpoint = tcpEndpoint('127.0.0.1', '2324');
  const controller = new AbortController();
  const pending = openAndroidTcp(endpoint, controller.signal, native);
  controller.abort();
  await expect(pending).rejects.toThrow(/cancelled/);
  const first = native.open.mock.calls[0]![0].id;
  expect(native.close).toHaveBeenCalledExactlyOnceWith({ id: first });
  const next = await openAndroidTcp(endpoint, undefined, native);
  const second = native.open.mock.calls[1]![0].id;
  try {
    expect(second).not.toBe(first);
    finishOpen();
    next.setReceiver(() => {});
    await next.write(Uint8Array.of(0, 255));
    expect(native.write).toHaveBeenCalledExactlyOnceWith({ id: second, data: 'AP8=' });
    expect(native.read).toHaveBeenCalledExactlyOnceWith({ id: second });
  } finally { await next.close(); }
});

it('never sends queued old bytes to a replacement TCP connection after a late write completes', async () => {
  let completeOldWrite!: () => void;
  const oldWrite = new Promise<void>((resolve) => { completeOldWrite = resolve; });
  const native = {
    open: vi.fn<TcpSocketPlugin['open']>().mockResolvedValue(undefined),
    read: vi.fn<TcpSocketPlugin['read']>(),
    write: vi.fn<TcpSocketPlugin['write']>().mockReturnValueOnce(oldWrite).mockResolvedValue(undefined),
    close: vi.fn<TcpSocketPlugin['close']>().mockResolvedValue(undefined),
  };
  const endpoint = tcpEndpoint('127.0.0.1', '2324');
  const first = await openAndroidTcp(endpoint, undefined, native);
  try {
    const rejected = Promise.all([
      expect(first.write(Uint8Array.of(0x58))).rejects.toThrow(/closed/),
      expect(first.write(Uint8Array.of(0x59))).rejects.toThrow(/closed/),
    ]);
    expect(native.write).toHaveBeenCalledExactlyOnceWith({ id: first.id, data: 'WA==' });
    await first.close();
    await rejected;

    const next = await openAndroidTcp(endpoint, undefined, native);
    try {
      expect(next.id).not.toBe(first.id);
      await next.write(Uint8Array.of(0x5a));
      completeOldWrite();
      // A second fresh send gives the old completion a chance to resume its drain.
      await next.write(Uint8Array.of(0xff));
      expect(native.write.mock.calls.map(([options]) => options)).toEqual([
        { id: first.id, data: 'WA==' }, { id: next.id, data: 'Wg==' }, { id: next.id, data: '/w==' },
      ]);
      expect(native.close).toHaveBeenCalledExactlyOnceWith({ id: first.id });
    } finally { await next.close(); }
  } finally { completeOldWrite(); await first.close(); }
});

it('times out a non-completing socket open and never starts I/O on it', async () => {
  vi.useFakeTimers();
  const native = {
    open: vi.fn<TcpSocketPlugin['open']>().mockImplementation(() => new Promise(() => {})),
    read: vi.fn<TcpSocketPlugin['read']>(),
    write: vi.fn<TcpSocketPlugin['write']>(),
    close: vi.fn<TcpSocketPlugin['close']>().mockResolvedValue(undefined),
  };
  const pending = openAndroidTcp(tcpEndpoint('127.0.0.1', '2324'), undefined, native);
  const failed = pending.catch((error: Error) => error.message);
  await vi.advanceTimersByTimeAsync(6_000);
  await expect(failed).resolves.toBe('TCP connection timed out');
  expect(native.close).toHaveBeenCalledExactlyOnceWith({ id: native.open.mock.calls[0]![0].id });
  expect(native.read).not.toHaveBeenCalled();
  expect(native.write).not.toHaveBeenCalled();
});

it.each([['https://localhost', '2324'], ['a:2324', '2324'], ['a@b', '2324'], ['a', '0'], ['a', '65536'], ['a', '1e3']])(
  'rejects an ambiguous or invalid endpoint %s:%s', (host, port) => {
    expect(() => tcpEndpoint(host, port)).toThrow();
  },
);

it('accepts a tailnet DNS host and an IPv6 literal with a separate port', () => {
  expect(tcpEndpoint(' bridge.example.ts.net ', '2324')).toEqual({ host: 'bridge.example.ts.net', port: 2324 });
  expect(tcpEndpoint('[fd7a:115c:a1e0::1]', '2324')).toEqual({ host: 'fd7a:115c:a1e0::1', port: 2324 });
});
