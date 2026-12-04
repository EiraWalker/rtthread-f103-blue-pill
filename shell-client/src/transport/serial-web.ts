import { validateSerialSettings } from './serial-settings';
import type { SerialSettings } from './serial-settings';
import { ByteTransport, deadline, exclusiveBackend } from './transport';
import type { Transport } from './transport';

interface SerialPort extends EventTarget {
  readonly readable: ReadableStream<Uint8Array> | null;
  readonly writable: WritableStream<Uint8Array> | null;
  getInfo(): { usbVendorId?: number; usbProductId?: number };
  open(options: Pick<SerialSettings, 'baudRate' | 'dataBits' | 'stopBits' | 'parity'> & { flowControl: 'none' | 'hardware' }): Promise<void>;
  setSignals(signals: { dataTerminalReady: boolean; requestToSend?: boolean }): Promise<void>;
  close(): Promise<void>;
}

interface SerialApi extends EventTarget {
  getPorts(): Promise<SerialPort[]>;
  requestPort(): Promise<SerialPort>;
}

function api(): SerialApi | undefined {
  if (globalThis.isSecureContext === false || typeof navigator === 'undefined') return;
  return (navigator as Navigator & { serial?: SerialApi }).serial;
}

const acquire = exclusiveBackend('Web Serial');
const ids = new WeakMap<SerialPort, string>();
let nextId = 0;

function id(port: SerialPort): string {
  const existing = ids.get(port);
  if (existing) return existing;
  const assigned = `web-${++nextId}`;
  ids.set(port, assigned);
  return assigned;
}

function label(port: SerialPort): string {
  const { usbVendorId, usbProductId } = port.getInfo();
  const hex = (n: number) => n.toString(16).padStart(4, '0');
  return usbVendorId === undefined || usbProductId === undefined ? 'Web Serial port' :
    `Web Serial USB ${hex(usbVendorId)}:${hex(usbProductId)}`;
}

export function hasWebSerial(): boolean { return typeof api()?.requestPort === 'function'; }

export async function listWebSerial(): Promise<string[]> {
  const serial = api();
  return serial ? (await deadline(serial.getPorts(), 8_000, 'List Web Serial ports')).map((port) => `${id(port)}: ${label(port)}`) : [];
}

export async function openWebSerial(settings: SerialSettings, signal?: AbortSignal): Promise<Transport> {
  signal?.throwIfAborted();
  settings = { ...settings };
  validateSerialSettings(settings);
  if (settings.flowControl === 'software') throw new Error('Web Serial does not support software flow control');
  const serial = api();
  if (!serial) throw new Error('Web Serial requires a supported browser and a secure context');
  const release = acquire();
  let port: SerialPort;
  try {
    if (settings.deviceId === undefined) {
      // Must run directly in the user's activation; no prior await or lazy import.
      port = await serial.requestPort();
    } else {
      const ports = await deadline(serial.getPorts(), 8_000, 'List Web Serial ports');
      const selected = ports.find((candidate) => id(candidate) === settings.deviceId);
      if (!selected) throw new Error(`Web Serial port ${settings.deviceId} is not connected or not authorized`);
      port = selected;
    }
    // Selection can complete after navigation. Never open a port for a canceled session.
    signal?.throwIfAborted();
  } catch (cause) { release(); throw cause; }

  let opened = false;
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  let writer: WritableStreamDefaultWriter<Uint8Array> | undefined;
  let setup: Promise<void> = Promise.resolve();
  const onDisconnect = (evt: Event) => {
    // Chromium bubbles a port event; early Web Serial implementations use event.port.
    if (evt.target === port || (evt as Event & { port?: SerialPort }).port === port) {
      link.fail(new Error('Web Serial port disconnected'));
    }
  };
  const link = new ByteTransport('serial', label(port), id(port), async (bytes) => {
    if (!writer) throw new Error('Web Serial output stream unavailable');
    await writer.write(bytes);
  }, async () => {
    signal?.removeEventListener('abort', onAbort);
    serial.removeEventListener('disconnect', onDisconnect);
    port.removeEventListener('disconnect', onDisconnect);
    await setup.catch(() => {});
    await Promise.allSettled([reader?.cancel(), writer?.abort()]);
    reader?.releaseLock();
    writer?.releaseLock();
    // If a real close fails, don't allow a new open over the uncertain native state.
    if (opened) await port.close();
    release();
  });
  const onAbort = () => link.fail(new Error('Web Serial open canceled'));

  serial.addEventListener('disconnect', onDisconnect);
  port.addEventListener('disconnect', onDisconnect);
  signal?.addEventListener('abort', onAbort, { once: true });
  const { baudRate, dataBits, stopBits, parity, flowControl, dtr, rts } = settings;
  setup = (async () => {
    await port.open({ baudRate, dataBits, stopBits, parity, flowControl });
    opened = true;
    link.ensureOpen();
    // The API does not accept initial line states in open(). The OS/driver can
    // pulse DTR/RTS before this call; don't wire these lines to reset if unsafe.
    await port.setSignals({ dataTerminalReady: dtr, ...(flowControl === 'hardware' ? {} : { requestToSend: rts }) });
    link.ensureOpen();
    if (!port.writable || !port.readable) throw new Error('Web Serial streams are unavailable');
    writer = port.writable.getWriter();
    reader = port.readable.getReader();
    void (async () => {
      while (true) {
        const { done, value } = await reader.read();
        if (done) throw new Error('Web Serial input stream ended');
        link.receive(value);
      }
    })().catch((cause: unknown) => link.fail(cause));
  })();
  try {
    await deadline(setup, 10_000, 'Open Web Serial port');
    link.ensureOpen();
    signal?.removeEventListener('abort', onAbort);
    return link;
  } catch (cause) {
    link.fail(cause);
    throw cause;
  }
}
