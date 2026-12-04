/** Pull adapters wait for asynchronous consumers; push adapters can ignore the result. */
export type ByteReceiver = (bytes: Uint8Array) => void | Promise<void>;

export interface Transport {
  readonly kind: 'ble' | 'serial' | 'tcp';
  readonly label: string;
  readonly id: string;
  write(bytes: Uint8Array, sensitive?: boolean): Promise<void>;
  close(): Promise<void>;
  setReceiver(callback: ByteReceiver): void;
  setDisconnectHandler(callback: (reason?: Error) => void): void;
}

export const WRITE_TIMEOUT_MS = 8_000;
const MAX_QUEUE_BYTES = 64 * 1024;
const MAX_QUEUE_ITEMS = 256;
const CLOSE_TIMEOUT_MS = 12_000;

export function asError(cause: unknown): Error {
  if (cause instanceof Error) return cause;
  if (cause && typeof cause === 'object' && 'message' in cause && typeof cause.message === 'string') {
    return new Error(cause.message);
  }
  return new Error(String(cause));
}

export async function deadline<T>(work: Promise<T>, ms: number, operation: string): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const timeout = new Promise<never>((_, reject) => {
      timer = setTimeout(() => reject(new Error(`${operation} timed out`)), ms);
    });
    return await Promise.race([work, timeout]);
  } finally {
    clearTimeout(timer);
  }
}

/** Holds an exclusive backend identity until the *actual* cleanup finishes. */
export function exclusiveBackend(name: string): () => () => void {
  let busy = false;
  return () => {
    if (busy) throw new Error(`${name} is already opening, open, or still closing`);
    busy = true;
    return () => { busy = false; };
  };
}

interface PendingWrite {
  bytes: Uint8Array;
  sensitive: boolean;
  resolve: () => void;
  reject: (reason: Error) => void;
}

/** One lifetime. Adapters own their resource and must never reuse this instance. */
export class ByteTransport implements Transport {
  #receiver?: ByteReceiver;
  #onDisconnect?: (reason?: Error) => void;
  #early: Uint8Array[] = [];
  #earlyBytes = 0;
  #queue: PendingWrite[] = [];
  #inFlight?: PendingWrite;
  #queuedBytes = 0;
  #running = false;
  #terminal?: Error;
  #lost = false;
  #reported = false;
  #close?: Promise<void>;

  constructor(
    readonly kind: Transport['kind'],
    readonly label: string,
    readonly id: string,
    private readonly send: (bytes: Uint8Array) => Promise<void>,
    private readonly release: () => Promise<void>,
    private readonly startReceive?: () => void,
  ) {}

  ensureOpen(): void {
    if (this.#terminal) throw this.#terminal;
  }

  receive(bytes: Uint8Array): void | Promise<void> {
    if (this.#terminal || bytes.length === 0) return;
    if (this.#receiver) {
      try {
        return this.#receiver(bytes.slice())?.catch((cause: unknown) => this.fail(cause));
      } catch (cause) { this.fail(cause); }
      return;
    }
    if (this.#earlyBytes + bytes.length > MAX_QUEUE_BYTES || this.#early.length >= MAX_QUEUE_ITEMS) {
      this.fail(new Error('Transport receive queue limit exceeded before receiver installation'));
      return;
    }
    this.#earlyBytes += bytes.length;
    this.#early.push(bytes.slice());
  }

  setReceiver(callback: ByteReceiver): void {
    if (this.#terminal) return;
    const first = this.#receiver === undefined;
    this.#receiver = callback;
    const early = this.#early;
    this.#early = [];
    this.#earlyBytes = 0;
    for (const bytes of early) this.receive(bytes);
    if (first && !this.#terminal) this.startReceive?.();
  }

  setDisconnectHandler(callback: (reason?: Error) => void): void {
    this.#onDisconnect = callback;
    this.#reportLost();
  }

  write(bytes: Uint8Array, sensitive = false): Promise<void> {
    if (this.#terminal) return Promise.reject(this.#terminal);
    if (bytes.length === 0) return Promise.resolve();
    if (this.#queuedBytes + bytes.length > MAX_QUEUE_BYTES || this.#queue.length >= MAX_QUEUE_ITEMS) {
      const reason = new Error('Transport write queue limit exceeded');
      this.fail(reason);
      return Promise.reject(reason);
    }
    return new Promise((resolve, reject) => {
      this.#queuedBytes += bytes.length;
      this.#queue.push({ bytes: bytes.slice(), sensitive, resolve, reject });
      if (!this.#running) void this.#drain();
    });
  }

  async #drain(): Promise<void> {
    this.#running = true;
    try {
      while (!this.#terminal && this.#queue.length > 0) {
        const entry = this.#queue[0]!;
        await deadline(this.#send(entry), WRITE_TIMEOUT_MS, 'Transport write');
        if (this.#terminal) break;
        this.#queue.shift();
        this.#queuedBytes -= entry.bytes.length;
        entry.resolve();
      }
    } catch (cause) {
      this.fail(cause);
    } finally {
      this.#running = false;
    }
  }

  async #send(entry: PendingWrite): Promise<void> {
    this.#inFlight = entry;
    try { await this.send(entry.bytes); }
    finally {
      if (entry.sensitive) entry.bytes.fill(0);
      this.#inFlight = undefined;
    }
  }

  fail(cause: unknown): void {
    if (this.#terminal) return;
    this.#lost = true;
    void this.#finish(asError(cause)).catch(() => {});
    this.#reportLost();
  }

  close(): Promise<void> {
    return this.#finish(new Error('Transport closed'));
  }

  #finish(reason: Error): Promise<void> {
    if (this.#close) return this.#close;
    this.#terminal = reason;
    this.#early = [];
    this.#earlyBytes = 0;
    this.#receiver = undefined;
    for (const entry of this.#queue) {
      if (entry.sensitive && entry !== this.#inFlight) entry.bytes.fill(0);
      entry.reject(reason);
    }
    this.#queue = [];
    this.#queuedBytes = 0;
    this.#close = deadline(Promise.resolve().then(this.release), CLOSE_TIMEOUT_MS, 'Transport close');
    return this.#close;
  }

  #reportLost(): void {
    if (!this.#lost || this.#reported || !this.#onDisconnect) return;
    this.#reported = true;
    this.#onDisconnect(this.#terminal);
  }
}
