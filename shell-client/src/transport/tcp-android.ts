import { registerPlugin } from '@capacitor/core';
import { ByteTransport, deadline, exclusiveBackend } from './transport';

export const TCP_DEFAULT_PORT = 2324;
const OPEN_MS = 6_000;
const MAX_CHUNK = 4096;
// A native read can contain 136 minimum-size BPM1 frames (30 bytes each).
// Feed smaller slices so valid coalesced input fits the bounded session queue.
const RECEIVE_SLICE_BYTES = 2048;
const acquire = exclusiveBackend('Android TCP');

type Connection = { id: string };
export type TcpEndpoint = { host: string; port: number };
export interface TcpSocketPlugin {
  open(options: Connection & TcpEndpoint): Promise<void>;
  read(options: Connection): Promise<{ data: string | null }>;
  write(options: Connection & { data: string }): Promise<void>;
  close(options: Connection): Promise<void>;
}

export const TCP_PLUGIN = 'BpmTcpSocket';
const socket = registerPlugin<TcpSocketPlugin>(TCP_PLUGIN);

export function tcpEndpoint(hostInput: string, portInput: string): TcpEndpoint {
  const hostText = hostInput.trim();
  const host = hostText.startsWith('[') && hostText.endsWith(']') ? hostText.slice(1, -1) : hostText;
  const ipv6 = host.length <= 45 && /^[0-9a-f:.]+$/i.test(host) && host.indexOf(':') < host.lastIndexOf(':');
  const dns = host === hostText && host.length <= 253 && host.replace(/\.$/, '').split('.')
    .every((label) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(label));
  if (!ipv6 && !dns) throw new Error('Enter a host name or IP address, without a URL or port.');
  const portText = portInput.trim();
  const port = Number(portText);
  if (!/^\d{1,5}$/.test(portText) || port < 1 || port > 65535) throw new Error('Enter a TCP port from 1 to 65535.');
  return { host, port };
}

export async function openAndroidTcp(endpoint: TcpEndpoint, signal?: AbortSignal, native = socket): Promise<ByteTransport> {
  const cancelled = new Error('TCP connection cancelled');
  if (signal?.aborted) throw cancelled;
  const connection = { id: globalThis.crypto.randomUUID() };
  const release = acquire();
  let live = true;
  const transport = new ByteTransport('tcp', 'TCP', connection.id, async (bytes) => {
    // Base64 is confined to Capacitor's JSON bridge, not the TCP stream.
    if (bytes.length > MAX_CHUNK) throw new Error('TCP write exceeds bridge chunk limit');
    await native.write({ ...connection, data: btoa(String.fromCharCode(...bytes)) });
  }, async () => {
    live = false;
    try { await native.close(connection); }
    finally { release(); }
  }, () => { void read(); });

  let abort!: () => void;
  const cancellation = new Promise<never>((_, reject) => { abort = () => reject(cancelled); });
  signal?.addEventListener('abort', abort, { once: true });
  try {
    await deadline(Promise.race([native.open({ ...connection, ...endpoint }), cancellation]), OPEN_MS, 'TCP connection');
    if (signal?.aborted) throw cancelled;
  } catch (error) {
    await transport.close();
    // Capacitor rejects with a bridge object, not necessarily a JS Error.
    if (error instanceof Error) throw error;
    throw new Error('Could not open TCP connection. Check the host, port and tailnet access.');
  } finally {
    signal?.removeEventListener('abort', abort);
  }

  // One outstanding read; pull again only after BPM1 processes the chunk.
  // This bounds bridge buffering and delivers verified final DATA before EOF.
  async function read() {
    try {
      while (live) {
        transport.ensureOpen();
        const { data } = await native.read(connection);
        if (!live) return;
        if (data === null) {
          transport.fail(new Error('TCP peer closed the connection'));
          return;
        }
        if (typeof data !== 'string' || !data.length || data.length > Math.ceil(MAX_CHUNK / 3) * 4) {
          throw new Error('Invalid TCP bridge chunk');
        }
        const decoded = Uint8Array.from(atob(data), (byte) => byte.charCodeAt(0));
        if (decoded.length > MAX_CHUNK) throw new Error('TCP bridge chunk exceeds its limit');
        for (let offset = 0; offset < decoded.length; offset += RECEIVE_SLICE_BYTES) {
          transport.ensureOpen();
          await transport.receive(decoded.subarray(offset, offset + RECEIVE_SLICE_BYTES));
        }
      }
    } catch {
      if (live) transport.fail(new Error('TCP receive failed'));
    }
  }
  return transport;
}
