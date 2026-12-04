import { afterEach, describe, expect, it, vi } from 'vitest';
import { openWebBle } from '../src/transport/ble';

const service = '0000ffe0-0000-1000-8000-00805f9b34fb';
const txId = '0000ffe1-0000-1000-8000-00805f9b34fb';
const rxId = '0000ffe2-0000-1000-8000-00805f9b34fb';

function fixture(withoutResponse = true) {
  const withResponse = vi.fn(async (_bytes: Uint8Array) => {});
  const noResponse = vi.fn(async (_bytes: Uint8Array) => {});
  let notify: (bytes: Uint8Array) => void;
  const input = Object.assign(new EventTarget(), {
    properties: { notify: true }, value: new DataView(new ArrayBuffer(0)),
    startNotifications: vi.fn(async () => { notify(Uint8Array.of(255, 0)); return input; }),
  });
  notify = (bytes) => {
    const storage = Uint8Array.of(42, ...bytes, 42);
    input.value = new DataView(storage.buffer, 1, bytes.length);
    input.dispatchEvent(new Event('characteristicvaluechanged'));
    storage.fill(99);
  };
  const output = { properties: { write: true, writeWithoutResponse: withoutResponse }, writeValueWithoutResponse: noResponse, writeValueWithResponse: withResponse };
  const getCharacteristic = vi.fn(async (uuid: string) => uuid === txId ? output : input);
  const gatt = {
    connect: vi.fn(async () => gatt), disconnect: vi.fn(),
    getPrimaryService: vi.fn(async () => ({ getCharacteristic })),
  };
  const device = Object.assign(new EventTarget(), { id: 'ble-id', name: 'DX32', gatt });
  const requestDevice = vi.fn(async () => device);
  vi.stubGlobal('navigator', { bluetooth: { requestDevice } });
  return { withResponse, noResponse, requestDevice, notify, device, gatt, getCharacteristic, input };
}

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('Web BLE', () => {
  it('passes the manufacturer selector to the browser without matching service advertisements', async () => {
    const target = fixture();
    const link = await openWebBle({ companyIdentifier: 0, dataPrefix: 'a001', mask: 'f00f' });
    try {
      expect(target.requestDevice).toHaveBeenCalledExactlyOnceWith({
        filters: [{ manufacturerData: [{ companyIdentifier: 0, dataPrefix: Uint8Array.of(160, 1), mask: Uint8Array.of(240, 15) }] }],
        optionalServices: [service],
      });
    } finally { await link.close(); }
  });

  it('does not reopen an unfiltered chooser when the browser rejects the filter request', async () => {
    const target = fixture();
    const cancelled = new DOMException('No device selected.', 'NotFoundError');
    target.requestDevice.mockRejectedValueOnce(cancelled);
    await expect(openWebBle({ companyIdentifier: 65535 })).rejects.toBe(cancelled);
    expect(target.requestDevice).toHaveBeenCalledExactlyOnceWith({
      filters: [{ manufacturerData: [{ companyIdentifier: 65535 }] }], optionalServices: [service],
    });
    expect(target.gatt.connect).not.toHaveBeenCalled();
    const next = await openWebBle();
    try {
      expect(target.requestDevice).toHaveBeenNthCalledWith(2, { acceptAllDevices: true, optionalServices: [service] });
    } finally { await next.close(); }
  });

  it('retries a transient GATT setup failure on the same selected device without reopening the picker', async () => {
    vi.useFakeTimers();
    const target = fixture();
    target.gatt.connect.mockRejectedValueOnce(new DOMException('Connection attempt failed.', 'NetworkError'));
    target.gatt.getPrimaryService.mockImplementationOnce(async () => {
      target.device.dispatchEvent(new Event('gattserverdisconnected'));
      throw new DOMException('GATT Server is disconnected. Cannot retrieve services.', 'NetworkError');
    });
    const opening = openWebBle();
    void opening.catch(() => {});
    await vi.advanceTimersByTimeAsync(0);
    expect(target.gatt.disconnect).toHaveBeenCalledTimes(1);
    await expect(openWebBle()).rejects.toThrow('already opening, open, or still closing');
    expect(target.requestDevice).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5_000);
    const link = await opening;
    try {
      expect(target.requestDevice).toHaveBeenCalledTimes(1);
      expect(target.gatt.connect).toHaveBeenCalledTimes(3);
      expect(target.gatt.disconnect).toHaveBeenCalledTimes(2);
      expect(target.getCharacteristic.mock.calls).toEqual([[txId], [rxId]]);
    } finally { await link.close(); }
  });

  it('bounds retries, releases the failed lease, and does not retry missing services', async () => {
    vi.useFakeTimers();
    const target = fixture();
    const unreachable = new DOMException('Connection attempt failed.', 'NetworkError');
    target.gatt.connect.mockRejectedValue(unreachable);
    const failed = expect(openWebBle()).rejects.toBe(unreachable);
    await vi.advanceTimersByTimeAsync(5_000);
    await failed;
    expect(target.gatt.connect).toHaveBeenCalledTimes(4);
    expect(target.requestDevice).toHaveBeenCalledTimes(1);

    target.gatt.connect.mockResolvedValue(target.gatt);
    const missing = new DOMException('Service not found.', 'NotFoundError');
    target.gatt.getPrimaryService.mockRejectedValue(missing);
    await expect(openWebBle()).rejects.toBe(missing);
    expect(target.gatt.connect).toHaveBeenCalledTimes(5);
  });

  it('keeps the lease after the setup deadline until outstanding GATT work has been disconnected', async () => {
    vi.useFakeTimers();
    const target = fixture();
    let finishConnect!: (value: typeof target.gatt) => void;
    target.gatt.connect.mockImplementationOnce(() => new Promise((resolve) => { finishConnect = resolve; }));
    const failed = expect(openWebBle()).rejects.toThrow('Connect to Web Bluetooth device timed out');
    await vi.advanceTimersByTimeAsync(30_000);
    await failed;
    expect(target.gatt.disconnect).toHaveBeenCalledTimes(1);
    await expect(openWebBle()).rejects.toThrow('already opening, open, or still closing');
    expect(target.requestDevice).toHaveBeenCalledTimes(1);

    finishConnect(target.gatt);
    await vi.advanceTimersByTimeAsync(0);
    expect(target.gatt.getPrimaryService).not.toHaveBeenCalled();
    expect(target.gatt.disconnect).toHaveBeenCalledTimes(2);
    const next = await openWebBle();
    try { expect(target.requestDevice).toHaveBeenCalledTimes(2); }
    finally { await next.close(); }
  });

  it('does not retry after notification subscription can enqueue bytes', async () => {
    const target = fixture();
    const lost = new DOMException('GATT Server disconnected.', 'NetworkError');
    target.input.startNotifications.mockImplementationOnce(async () => {
      target.notify(Uint8Array.of(1, 2));
      throw lost;
    });
    await expect(openWebBle()).rejects.toBe(lost);
    expect(target.gatt.connect).toHaveBeenCalledTimes(1);
    expect(target.gatt.disconnect).toHaveBeenCalledTimes(1);
  });

  it('launches the picker synchronously and preserves early notification DataView offsets', async () => {
    const target = fixture();
    const opening = openWebBle();
    expect(target.requestDevice).toHaveBeenCalledExactlyOnceWith({ acceptAllDevices: true, optionalServices: [service] });
    const link = await opening;
    try {
      expect(target.gatt.getPrimaryService).toHaveBeenCalledExactlyOnceWith(service);
      expect(target.getCharacteristic.mock.calls).toEqual([[txId], [rxId]]);
      const data = vi.fn();
      link.setReceiver(data);
      expect(data).toHaveBeenCalledExactlyOnceWith(Uint8Array.of(255, 0));
    } finally { await link.close(); }
  });

  it('paces 20-byte chunks and does not interleave writes', async () => {
    vi.useFakeTimers();
    const target = fixture();
    const link = await openWebBle();
    try {
      const a = link.write(new Uint8Array(41).fill(1));
      const b = link.write(Uint8Array.of(2));
      await vi.advanceTimersByTimeAsync(2);
      expect(target.noResponse.mock.calls.map(([data]) => data.length)).toEqual([20]);
      await vi.advanceTimersByTimeAsync(20);
      await Promise.all([a, b]);
      expect(target.noResponse.mock.calls.map(([data]) => [data.length, data[0]])).toEqual([[20, 1], [20, 1], [1, 1], [1, 2]]);
      expect(target.withResponse).not.toHaveBeenCalled();
    } finally { await link.close(); }
  });

  it('reports unexpected disconnect and ignores notifications from the previous generation', async () => {
    const old = fixture(false);
    const first = await openWebBle();
    const disconnect = vi.fn();
    first.setDisconnectHandler(disconnect);
    old.device.dispatchEvent(new Event('gattserverdisconnected'));
    await first.close();
    const fresh = fixture(false);
    const second = await openWebBle();
    try {
      const receive = vi.fn();
      second.setReceiver(receive);
      receive.mockClear();
      old.notify(Uint8Array.of(5));
      fresh.notify(Uint8Array.of(6));
      expect(disconnect).toHaveBeenCalledTimes(1);
      expect(receive).toHaveBeenCalledExactlyOnceWith(Uint8Array.of(6));
    } finally { await second.close(); }
  });
});
