import {
  answerChallenge, BpmRecordParser, createHello, decodeData, encodeData, importBpmPsk,
  MAX_PAYLOAD, Packet, verifyDone,
} from './bpm1';
import type { BpmPsk, ChallengeReply } from './bpm1';

const HANDSHAKE_MS = 5_000;
const RECORD_MS = 2_000;
const WRITE_MS = 5_000;
const MAX_RX_PACKETS = 128;
const MAX_TX_BYTES = 32 * 1024; // Accept one full TerminalRouter paste.
const MAX_TX_REQUESTS = 256;

type Frame = Uint8Array<ArrayBuffer>;
type DirectionKeys = Pick<ChallengeReply, 'c2s' | 's2c'>;

type Deferred<T> = { promise: Promise<T>; resolve: (value: T) => void; reject: (error: Error) => void };
type HandshakeResponse = Deferred<Frame> & { type: number; dispatched: boolean };
function defer<T>(): Deferred<T> {
  let resolve!: Deferred<T>['resolve'];
  let reject!: Deferred<T>['reject'];
  const promise = new Promise<T>((accept, refuse) => { resolve = accept; reject = refuse; });
  return { promise, resolve, reject };
}

const asError = (reason: unknown) => reason instanceof Error ? reason : new Error('BPM1 session failed');
const ignore = () => {};

/** An open, ordered byte stream. A write settles when the adapter no longer needs the buffer. */
export interface BpmByteStream {
  write(bytes: Uint8Array): Promise<void>;
  setReceiver(callback: (bytes: Uint8Array) => void | Promise<void>): void;
  setDisconnectHandler(callback: (reason?: Error) => void): void;
}

/** One authenticated session. The caller owns the byte stream and any application prompt gate. */
export class BpmSession {
  private readonly parser = new BpmRecordParser();
  private readonly incoming: Frame[] = [];
  private readonly outgoing: (Deferred<void> & { bytes: Uint8Array })[] = [];
  private txBytes = 0;
  private rxWork?: Promise<void>;
  private txBusy = false;
  private canQueueServerData = false;
  private keys?: DirectionKeys;
  private nextRx = 1n;
  private nextTx = 1n;
  private closed?: Error;
  private disposed = false;
  private auth?: Deferred<string>;
  private response?: HandshakeResponse;
  private finishWrite?: (error?: Error) => void;
  private handshakeTimer?: ReturnType<typeof setTimeout>;
  private recordTimer?: ReturnType<typeof setTimeout>;
  private handshakeDeadline?: number;
  private recordDeadline?: number;

  constructor(
    private readonly transport: BpmByteStream,
    private readonly onData: (bytes: Uint8Array) => void,
    private readonly onInvalid: (error: Error) => void,
  ) {
    transport.setDisconnectHandler((reason) => this.invalidate(reason ?? new Error('BPM1 transport disconnected')));
    if (!this.closed) transport.setReceiver((bytes) => this.receive(bytes));
  }

  authenticate(psk: Uint8Array, expectedUid?: string): Promise<string> {
    if (this.closed) return Promise.reject(this.closed);
    if (this.auth || this.keys) return Promise.reject(new Error('BPM1 authentication already started'));
    if (psk.length !== 32) return Promise.reject(new Error('BPM1 PSK must contain 32 bytes'));
    if (expectedUid !== undefined && !/^[0-9a-f]{24}$/i.test(expectedUid)) {
      return Promise.reject(new Error('Expected board UID must contain 24 hex digits'));
    }
    if (!globalThis.crypto?.subtle) return Promise.reject(new Error('BPM1 requires Web Crypto in a secure context'));
    const auth = this.auth = defer<string>();
    this.handshakeDeadline = performance.now() + HANDSHAKE_MS;
    this.handshakeTimer = setTimeout(() => this.invalidate(new Error('BPM1 handshake timed out')), HANDSHAKE_MS);
    void this.prepareChallenge(importBpmPsk(psk), expectedUid)
      .then((reply) => this.finishHandshake(reply))
      .catch((reason: unknown) => this.invalidate(asError(reason)));
    return auth.promise;
  }

  async send(bytes: Uint8Array): Promise<void> {
    if (this.closed) throw this.closed;
    if (!this.keys) throw new Error('BPM1 is not authenticated');
    if (bytes.length === 0) return;
    if (bytes.length > MAX_TX_BYTES - this.txBytes || this.outgoing.length >= MAX_TX_REQUESTS) {
      const error = new Error('BPM1 send queue is full');
      this.invalidate(error);
      throw error;
    }
    const job = { ...defer<void>(), bytes: new Uint8Array(bytes) };
    this.outgoing.push(job);
    this.txBytes += job.bytes.length;
    void this.drainTx();
    return job.promise;
  }

  dispose(): void {
    this.disposed = true;
    this.stop(new Error('BPM1 session disposed'));
  }

  private async prepareChallenge(key: Promise<BpmPsk>, expectedUid?: string): Promise<ChallengeReply> {
    const nc = globalThis.crypto.getRandomValues(new Uint8Array(16));
    try {
      const [psk, packet] = await Promise.all([key, this.exchange(createHello(nc), Packet.challenge)]);
      try {
        this.assertLive();
        return await answerChallenge(psk, nc, packet, expectedUid);
      } finally {
        packet.fill(0);
      }
    } finally {
      nc.fill(0);
    }
  }

  private async finishHandshake(reply: ChallengeReply): Promise<void> {
    try {
      this.assertLive();
      const done = await this.exchange(reply.proof, Packet.done);
      try {
        this.assertLive();
        await verifyDone(reply, done);
      } finally {
        done.fill(0);
      }
      this.assertLive();
      this.keys = { c2s: reply.c2s, s2c: reply.s2c };
      clearTimeout(this.handshakeTimer);
      this.handshakeDeadline = undefined;
      this.auth!.resolve(reply.uid);
      this.auth = undefined;
      void this.drainRx();
    } finally {
      reply.transcript.fill(0);
    }
  }

  private async exchange(frame: Frame, expected: number): Promise<Frame> {
    const response: HandshakeResponse = { ...defer<Frame>(), type: expected, dispatched: false };
    this.response = response;
    const [packet] = await Promise.all([
      response.promise,
      this.writeFrame(frame, () => { response.dispatched = true; }),
    ]);
    return packet;
  }

  private receive(bytes: Uint8Array): void | Promise<void> {
    if (this.closed || bytes.length === 0) return;
    try {
      this.assertLive();
      const pending = this.parser.pendingRecordId;
      const now = performance.now();
      this.parser.push(bytes, (packet) => {
        const type = packet[2];
        const response = this.response;
        if (response?.dispatched && response.type === type) {
          this.response = undefined;
          // DONE and the first DATA record may share one receive chunk. Queue now,
          // but drain only after verified DONE publishes the directional keys.
          this.canQueueServerData = type === Packet.done;
          response.resolve(packet);
        } else if (this.canQueueServerData && type === Packet.s2c) {
          if (this.incoming.length >= MAX_RX_PACKETS) throw new Error('BPM1 receive queue is full');
          this.incoming.push(packet);
        } else {
          throw new Error('Unexpected BPM1 packet for current session state or direction');
        }
      });
      if (pending !== this.parser.pendingRecordId) {
        clearTimeout(this.recordTimer);
        this.recordDeadline = undefined;
        if (this.parser.pendingRecordId !== undefined) {
          this.recordDeadline = now + RECORD_MS;
          this.recordTimer = setTimeout(() => this.invalidate(new Error('Incomplete BPM1 stream record timed out')), RECORD_MS);
        }
      }
      if (this.keys) return this.drainRx();
      if (this.incoming.length) {
        // DATA can follow DONE in the same chunk, before its proof settles.
        // A pull adapter must wait for it without blocking the write side.
        return this.auth?.promise.then(() => this.drainRx(), ignore);
      }
    } catch (reason) {
      this.invalidate(asError(reason));
    }
  }

  private drainRx(): Promise<void> | undefined {
    if (!this.keys || !this.incoming.length) return;
    const key = this.keys.s2c;
    return this.rxWork ??= Promise.resolve().then(() => this.verifyIncoming(key));
  }

  private async verifyIncoming(key: CryptoKey): Promise<void> {
    try {
      while (!this.closed && this.incoming.length) {
        this.assertLive();
        const packet = this.incoming.shift()!;
        let payload: Uint8Array | undefined;
        try {
          payload = await decodeData(key, this.nextRx, packet);
          this.assertLive();
        } catch (error) {
          payload?.fill(0);
          throw error;
        } finally {
          packet.fill(0);
        }
        this.nextRx++;
        this.onData(payload);
      }
    } catch (reason) {
      this.invalidate(asError(reason));
    } finally {
      this.rxWork = undefined;
    }
  }

  private async drainTx(): Promise<void> {
    if (this.txBusy || !this.keys) return;
    this.txBusy = true;
    try {
      const key = this.keys.c2s;
      while (!this.closed && this.outgoing.length) {
        const job = this.outgoing[0]!;
        for (let offset = 0; offset < job.bytes.length; offset += MAX_PAYLOAD) {
          this.assertLive();
          const packet = await encodeData(key, this.nextTx, job.bytes.subarray(offset, offset + MAX_PAYLOAD));
          await this.writeFrame(packet);
          this.assertLive();
          this.nextTx++;
        }
        this.outgoing.shift();
        this.txBytes -= job.bytes.length;
        job.bytes.fill(0);
        job.resolve();
      }
    } catch (reason) {
      this.invalidate(asError(reason));
    } finally {
      this.txBusy = false;
    }
  }

  private writeFrame(frame: Frame, onDispatch?: () => void): Promise<void> {
    try {
      this.assertLive();
    } catch (error) {
      frame.fill(0);
      return Promise.reject(error);
    }
    const result = defer<void>();
    const deadline = performance.now() + WRITE_MS;
    const timeoutError = () => new Error('BPM1 transport write timed out');
    const timer = setTimeout(() => finish(timeoutError()), WRITE_MS);
    const finish = (error?: Error) => {
      if (this.finishWrite !== finish) return; // Stale result after disposal or timeout.
      this.finishWrite = undefined;
      clearTimeout(timer);
      if (error) result.reject(error);
      else if (performance.now() >= deadline) result.reject(timeoutError());
      else result.resolve();
    };
    this.finishWrite = finish;
    void Promise.resolve().then(async () => {
      try {
        this.assertLive();
        onDispatch?.();
        await this.transport.write(frame);
      } finally {
        // A transport may still be consuming these bytes when a session deadline
        // fires. Wipe only once that actual write settles or was never dispatched.
        frame.fill(0);
      }
    }).then(() => finish(), (cause: unknown) => finish(new Error('BPM1 transport write failed', { cause })));
    return result.promise;
  }

  private assertLive(): void {
    if (this.closed) throw this.closed;
    const now = performance.now();
    if (this.handshakeDeadline !== undefined && now >= this.handshakeDeadline) throw new Error('BPM1 handshake timed out');
    if (this.recordDeadline !== undefined && now >= this.recordDeadline) throw new Error('Incomplete BPM1 stream record timed out');
  }

  private invalidate(error: Error): void {
    if (!this.stop(error)) return;
    // A transport may deliver an already-buffered event in the constructor.
    queueMicrotask(() => { if (!this.disposed) this.onInvalid(error); });
  }

  private stop(error: Error): boolean {
    if (this.closed) return false;
    this.closed = error;
    clearTimeout(this.handshakeTimer);
    clearTimeout(this.recordTimer);
    this.handshakeDeadline = this.recordDeadline = undefined;
    this.finishWrite?.(error);
    this.response?.reject(error);
    this.auth?.reject(error);
    this.auth = this.response = this.keys = undefined;
    this.parser.clear();
    for (const packet of this.incoming) packet.fill(0);
    this.incoming.length = 0;
    for (const job of this.outgoing) {
      job.bytes.fill(0);
      job.reject(error);
    }
    this.outgoing.length = this.txBytes = 0;
    this.transport.setReceiver(ignore);
    this.transport.setDisconnectHandler(ignore);
    return true;
  }
}
