import type { LocalShell } from './local-shell';

export interface RemoteInput {
  send(bytes: Uint8Array): Promise<void>;
  close(): void;
  fail(error: unknown): void;
}

const MAX_PENDING = 32 * 1024;

export class TerminalRouter {
  private remote?: RemoteInput;
  private ready = false;
  private blocked = false;
  private tail = Promise.resolve();
  private pending = 0;
  private readonly encoder = new TextEncoder();

  constructor(private readonly local: Pick<LocalShell, 'activate' | 'deactivate' | 'input'>) {}

  connecting(): void { this.blocked = true; this.local.deactivate(); }

  attach(remote: RemoteInput, ready: boolean): void {
    this.blocked = false;
    this.local.deactivate();
    this.remote = remote;
    this.ready = ready;
  }

  enable(remote: RemoteInput): void { if (this.remote === remote) this.ready = true; }

  returnLocal(): void {
    this.remote = undefined;
    this.blocked = this.ready = false;
    this.tail = Promise.resolve();
    this.pending = 0;
    this.local.activate();
  }

  input(value: string): void {
    const remote = this.remote;
    if (!remote) { if (!this.blocked) this.local.input(value); return; }
    // Do not send the local escape, or any remainder of the same input event.
    if (value.includes('\x1d')) { remote.close(); return; }
    if (!value || !this.ready) return;
    if (value.length > MAX_PENDING) { remote.fail(new Error('Terminal input is too large.')); return; }
    this.enqueue(remote, this.encoder.encode(value));
  }

  binary(value: string): void {
    const remote = this.remote;
    if (!remote || !this.ready || !value) return;
    if (value.length > MAX_PENDING) { remote.fail(new Error('Terminal input is too large.')); return; }
    this.enqueue(remote, Uint8Array.from(value, (byte) => byte.charCodeAt(0)));
  }

  private enqueue(remote: RemoteInput, bytes: Uint8Array): void {
    if (bytes.length > MAX_PENDING - this.pending) { remote.fail(new Error('Terminal input queue is full.')); return; }
    this.pending += bytes.length;
    this.tail = this.tail.then(async () => {
      if (this.remote === remote) await remote.send(bytes);
    }).catch((error: unknown) => {
      if (this.remote === remote) remote.fail(error);
    }).finally(() => {
      if (this.remote === remote) this.pending -= bytes.length;
    });
  }
}

// Firmware sends this exact ASCII token inside the styled native MSH prompt.
export class MshPrompt {
  private matched = 0;
  private seen = false;

  observe(bytes: Uint8Array): boolean {
    if (this.seen) return true;
    const marker = 'msh >';
    for (const byte of bytes) {
      if (byte === marker.charCodeAt(this.matched)) this.matched++;
      else this.matched = byte === marker.charCodeAt(0) ? 1 : 0;
      if (this.matched === marker.length) { this.seen = true; return true; }
    }
    return false;
  }
}
