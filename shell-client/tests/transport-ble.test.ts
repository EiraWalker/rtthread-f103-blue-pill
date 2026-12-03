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
  return { withResponse, noResponse, requestDevice, notify, device, gatt, getCharacteristic };
}

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe('Web BLE', () => {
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
