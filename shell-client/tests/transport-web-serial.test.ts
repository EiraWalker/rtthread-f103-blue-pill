import { afterEach, describe, expect, it, vi } from 'vitest';
import { defaultSerialSettings } from '../src/transport/serial-settings';
import { listWebSerial, openWebSerial } from '../src/transport/serial-web';

function fixture() {
  const output = vi.fn<(bytes: Uint8Array) => void>();
  let input!: ReadableStreamDefaultController<Uint8Array>;
  const port = Object.assign(new EventTarget(), {
    readable: new ReadableStream<Uint8Array>({ start(controller) { input = controller; } }),
    writable: new WritableStream<Uint8Array>({ write(bytes) { output(bytes); } }),
    getInfo: () => ({ usbVendorId: 0x1a86, usbProductId: 0x7523 }),
    open: vi.fn(async () => {}), close: vi.fn(async () => {}),
    setSignals: vi.fn(async () => {}),
  });
  const api = Object.assign(new EventTarget(), {
    getPorts: vi.fn(async () => [port]),
    requestPort: vi.fn(async () => port),
  });
  vi.stubGlobal('navigator', { serial: api });
  return { port, input, output, api };
}

afterEach(() => vi.unstubAllGlobals());

describe('Web Serial', () => {
  it('opens the picker in the caller stack, sets safe default lines, exchanges raw bytes, and releases locks', async () => {
    const { port, api, input, output } = fixture();
    const opening = openWebSerial(defaultSerialSettings);
    expect(api.requestPort).toHaveBeenCalledTimes(1);
    expect(api.getPorts).not.toHaveBeenCalled();
    const link = await opening;
    try {
      expect(port.open).toHaveBeenCalledWith({ baudRate: 115200, dataBits: 8, stopBits: 1, parity: 'none', flowControl: 'none' });
      expect(port.setSignals).toHaveBeenCalledWith({ dataTerminalReady: false, requestToSend: false });
      input.enqueue(Uint8Array.of(0, 255, 10));
      const data = await new Promise<Uint8Array>((resolve) => link.setReceiver(resolve));
      expect(data).toEqual(Uint8Array.of(0, 255, 10));
      await link.write(Uint8Array.of(3, 255));
      expect(output).toHaveBeenCalledExactlyOnceWith(Uint8Array.of(3, 255));
    } finally { await link.close(); }
    expect(port.writable.locked).toBe(false);
    expect(port.readable.locked).toBe(false);
    expect(port.close).toHaveBeenCalledTimes(1);
  });

  it('lists permissioned ports without opening and requires an exact explicit port ID', async () => {
    const { port, api } = fixture();
    const entries = await listWebSerial();
    expect(entries).toEqual([expect.stringMatching(/^web-\d+: Web Serial USB 1a86:7523$/)]);
    const selected = entries[0]!.split(':')[0]!;
    await expect(openWebSerial({ ...defaultSerialSettings, deviceId: 'web-999' })).rejects.toThrow(/not connected/i);
    expect(port.open).not.toHaveBeenCalled();
    expect(api.requestPort).not.toHaveBeenCalled();
    await (await openWebSerial({ ...defaultSerialSettings, deviceId: selected })).close();
  });

  it('rejects unsupported software flow control before opening a picker', async () => {
    const { api } = fixture();
    await expect(openWebSerial({ ...defaultSerialSettings, flowControl: 'software' })).rejects.toThrow(/software flow control/i);
    expect(api.requestPort).not.toHaveBeenCalled();
  });

  it('reports unplug exactly once and ignores later reads', async () => {
    const { api, port } = fixture();
    const link = await openWebSerial(defaultSerialSettings);
    const lost = vi.fn();
    api.dispatchEvent(Object.assign(new Event('disconnect'), { port }));
    link.setDisconnectHandler(lost);
    await link.close();
    api.dispatchEvent(Object.assign(new Event('disconnect'), { port }));
    expect(lost).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ message: expect.stringMatching(/disconnected/) }));
  });
});
