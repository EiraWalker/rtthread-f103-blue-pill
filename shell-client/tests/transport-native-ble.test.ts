import { beforeEach, describe, expect, it, vi } from 'vitest';

const fixture = vi.hoisted(() => {
  const listeners = new Map<string, (event: { value: string }) => void>();
  const addListener = vi.fn(async (name: string, callback: (event: { value: string }) => void) => {
    listeners.set(name, callback);
    return { async remove() { listeners.delete(name); } };
  });
  const initialize = vi.fn(async () => {});
  const requestDevice = vi.fn(async () => ({ deviceId: 'selected', name: 'DX32' }));
  const disconnect = vi.fn(async () => {});
  const connect = vi.fn(async () => {});
  const getServices = vi.fn(async () => [{
    uuid: '0000ffe0-0000-1000-8000-00805f9b34fb',
    characteristics: [
      { uuid: '0000ffe1-0000-1000-8000-00805f9b34fb', properties: { write: true, writeWithoutResponse: false } },
      { uuid: '0000ffe2-0000-1000-8000-00805f9b34fb', properties: { notify: true } },
    ],
  }]);
  const write = vi.fn(async () => {});
  const writeWithoutResponse = vi.fn(async () => {});
  const notification = 'notification|selected|0000ffe0-0000-1000-8000-00805f9b34fb|0000ffe2-0000-1000-8000-00805f9b34fb';
  const startNotifications = vi.fn(async () => { listeners.get(notification)?.({ value: '00ff' }); });
  return { listeners, addListener, connect, disconnect, initialize, requestDevice, getServices, write, writeWithoutResponse, startNotifications, notification };
});

vi.mock('@capacitor-community/bluetooth-le', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@capacitor-community/bluetooth-le')>();
  return {
    ...actual,
    BleClient: fixture,
    BluetoothLe: { addListener: fixture.addListener, startNotifications: fixture.startNotifications },
  };
});

let openAndroidBle: typeof import('../src/transport/ble').openAndroidBle;
beforeEach(async () => {
  vi.resetModules();
  vi.resetAllMocks();
  fixture.listeners.clear();
  ({ openAndroidBle } = await import('../src/transport/ble'));
});

describe('Android BLE', () => {
  it('uses the native chooser manufacturer filter, including a zero-byte prefix for company-only matching', async () => {
    for (const [data, filter] of [
      [{ companyIdentifier: 65535 }, { companyIdentifier: 65535, dataPrefix: new Uint8Array(0) }],
      [{ companyIdentifier: 0, dataPrefix: '10ff', mask: 'f0ff' },
        { companyIdentifier: 0, dataPrefix: Uint8Array.of(16, 255), mask: Uint8Array.of(240, 255) }],
    ] as const) {
      const link = await openAndroidBle(data);
      try { expect(fixture.requestDevice).toHaveBeenLastCalledWith({ manufacturerData: [filter] }); }
      finally { await link.close(); }
    }
    const unfiltered = await openAndroidBle();
    try { expect(fixture.requestDevice).toHaveBeenLastCalledWith(); }
    finally { await unfiltered.close(); }
  });

  it('receives early data, writes with response when required, and scopes callbacks to one lifetime', async () => {
    const first = await openAndroidBle();
    const oldNotification = fixture.listeners.get(fixture.notification);
    const oldDisconnect = fixture.listeners.get('disconnected|selected');
    try {
      const rx = vi.fn();
      first.setReceiver(rx);
      expect(rx).toHaveBeenCalledExactlyOnceWith(Uint8Array.of(0, 255));
      await first.write(Uint8Array.of(1));
      expect(fixture.write).toHaveBeenCalledTimes(1);
      expect(fixture.writeWithoutResponse).not.toHaveBeenCalled();
    } finally { await first.close(); }
    expect(fixture.listeners.size).toBe(0);
    const second = await openAndroidBle();
    try {
      const rx = vi.fn();
      const lost = vi.fn();
      second.setReceiver(rx);
      second.setDisconnectHandler(lost);
      rx.mockClear();
      oldNotification?.({ value: '1234' });
      oldDisconnect?.({ value: '' });
      fixture.listeners.get(fixture.notification)?.({ value: 'abcd' });
      expect(rx).toHaveBeenCalledExactlyOnceWith(Uint8Array.of(0xab, 0xcd));
      expect(lost).not.toHaveBeenCalled();
    } finally { await second.close(); }
  });

  it('reopens only after retrying a rejected native disconnect', async () => {
    const first = await openAndroidBle();
    const failure = new Error('Disconnection timeout.');
    fixture.disconnect.mockRejectedValueOnce(failure);

    await expect(first.close()).rejects.toBe(failure);
    expect(fixture.listeners.size).toBe(0);

    fixture.requestDevice.mockResolvedValueOnce({ deviceId: 'other', name: 'Other peripheral' });
    const second = await openAndroidBle();
    try {
      expect(fixture.disconnect).toHaveBeenNthCalledWith(2, 'selected');
      expect(second.id).toBe('other');
      expect(fixture.disconnect.mock.invocationCallOrder[1]!).toBeLessThan(fixture.requestDevice.mock.invocationCallOrder[1]!);
    } finally { await second.close(); }
  });

  it.each(['succeeds', 'rejects'] as const)('holds the backend after a retry times out until native cleanup %s', async (outcome) => {
    vi.useFakeTimers();
    let settleRetry: (() => void) | undefined;
    try {
      const first = await openAndroidBle();
      fixture.disconnect.mockRejectedValueOnce(new Error('Disconnection timeout.'));
      await expect(first.close()).rejects.toThrow('Disconnection timeout.');
      fixture.disconnect.mockImplementationOnce(() => new Promise<void>((resolve, reject) => {
        settleRetry = outcome === 'succeeds' ? resolve : () => reject(new Error('Disconnection timeout.'));
      }));

      const retry = openAndroidBle().catch((cause: unknown) => cause);
      await vi.advanceTimersByTimeAsync(0);
      await expect(openAndroidBle()).rejects.toThrow(/closing/i);
      await vi.advanceTimersByTimeAsync(12_000);
      expect(await retry).toEqual(expect.objectContaining({ message: 'Retry Android Bluetooth LE disconnect timed out' }));
      await expect(openAndroidBle()).rejects.toThrow(/closing/i);
      expect(fixture.disconnect).toHaveBeenCalledTimes(2);
      expect(fixture.requestDevice).toHaveBeenCalledTimes(1);
      expect(fixture.connect).toHaveBeenCalledTimes(1);

      settleRetry?.();
      await vi.advanceTimersByTimeAsync(0);
      const second = await openAndroidBle();
      try {
        expect(fixture.disconnect).toHaveBeenCalledTimes(outcome === 'succeeds' ? 2 : 3);
        expect(fixture.connect).toHaveBeenCalledTimes(2);
      } finally { await second.close(); }
    } finally {
      settleRetry?.();
      vi.useRealTimers();
    }
  });

  it('holds the backend through unresolved setup and its subsequent physical cleanup', async () => {
    vi.useFakeTimers();
    let finishConnect: (() => void) | undefined;
    let finishDisconnect: (() => void) | undefined;
    fixture.connect.mockImplementationOnce(() => new Promise<void>((resolve) => { finishConnect = resolve; }));
    fixture.disconnect.mockImplementationOnce(() => new Promise<void>((resolve) => { finishDisconnect = resolve; }));
    try {
      const first = expect(openAndroidBle()).rejects.toThrow(/Connect to Android Bluetooth LE device timed out/i);
      await vi.advanceTimersByTimeAsync(20_000);
      await first;
      await expect(openAndroidBle()).rejects.toThrow(/closing/i);
      expect(fixture.disconnect).not.toHaveBeenCalled();

      finishConnect?.();
      await vi.advanceTimersByTimeAsync(12_000);
      await expect(openAndroidBle()).rejects.toThrow(/closing/i);
      expect(fixture.getServices).not.toHaveBeenCalled();
      expect(fixture.disconnect).toHaveBeenCalledTimes(1);
      expect(fixture.requestDevice).toHaveBeenCalledTimes(1);

      finishDisconnect?.();
      await vi.advanceTimersByTimeAsync(0);
      expect(fixture.listeners.size).toBe(0);
      await (await openAndroidBle()).close();
    } finally {
      finishConnect?.();
      finishDisconnect?.();
      vi.useRealTimers();
    }
  });

  it('holds the backend while a timed-out chooser is still unresolved', async () => {
    vi.useFakeTimers();
    let finish!: (device: { name: string; deviceId: string }) => void;
    fixture.requestDevice.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    try {
      const first = expect(openAndroidBle()).rejects.toThrow(/timed out/i);
      await vi.advanceTimersByTimeAsync(75_000);
      await first;
      await expect(openAndroidBle()).rejects.toThrow(/closing/i);
      finish({ name: 'late', deviceId: 'selected' });
      for (let i = 0; i < 5; i++) await Promise.resolve();
      expect(fixture.connect).not.toHaveBeenCalled();
      await (await openAndroidBle()).close();
    } finally { vi.useRealTimers(); }
  });
});
