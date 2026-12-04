import { describe, expect, it, vi } from 'vitest';
import { defaultSerialSettings } from '../src/transport/serial-settings';
import { listAndroidSerial, openAndroidSerial } from '../src/transport/serial-android';
import type { UsbSerialPlugin } from '@leeskies/capacitor-usb-serial';

function fixture(allowed = true) {
  const events = new Map<string, (evt: object) => void>();
  const removals = vi.fn();
  const emit = (name: string, evt: object) => events.get(name)?.(evt);
  const device = { deviceId: 'dev_1', deviceName: '/dev/bus/usb/1', vendorId: 0x1a86, productId: 0x7523, portCount: 1, driverType: 'Ch34xSerialDriver', hasPermission: false };
  const plugin = {
    listDevices: vi.fn(async () => ({ devices: [device] })),
    addListener: vi.fn(async (name: string, callback: (evt: object) => void) => {
      events.set(name, callback);
      return { async remove() { removals(name); events.delete(name); } };
    }),
    requestPermission: vi.fn(async () => ({ granted: false })),
    hasPermission: vi.fn(async () => ({ granted: allowed })),
    open: vi.fn(async () => ({ portId: 'port_1' })),
    close: vi.fn(async () => {}),
    setParameters: vi.fn(async () => {}),
    getSupportedControlLines: vi.fn(async () => ({ dtr: true, rts: true })),
    getSupportedFlowControl: vi.fn(async () => ({ modes: ['none', 'rts_cts'] })),
    setDTR: vi.fn(async () => {}), setRTS: vi.fn(async () => {}), setFlowControl: vi.fn(async () => {}),
    startReading: vi.fn(async () => { emit('data', { portId: 'port_wrong', data: 'YQ==' }); emit('data', { portId: 'port_1', data: 'AP8K' }); }),
    write: vi.fn(async () => ({ bytesWritten: 3 })),
  };
  return { plugin, target: plugin as unknown as UsbSerialPlugin, emit, removals, events };
}

const selected = { ...defaultSerialSettings, deviceId: 'dev_1' };

describe('Android USB Serial', () => {
  it('lists candidates but never opens an unselected device, even if it is the only candidate', async () => {
    const { plugin, target } = fixture();
    expect(await listAndroidSerial(target)).toEqual([{ id: 'dev_1', label: 'Android USB 1a86:7523 (Ch34xSerialDriver)' }]);
    await expect(openAndroidSerial(defaultSerialSettings, target)).rejects.toThrow(/device id/i);
    await expect(openAndroidSerial({ ...selected, deviceId: 'dev_other' }, target)).rejects.toThrow(/not connected/i);
    expect(plugin.requestPermission).not.toHaveBeenCalled();
    expect(plugin.open).not.toHaveBeenCalled();
  });

  it('trusts the UsbManager grant readback, preserves startup binary data, and applies safe line settings', async () => {
    const { plugin, target } = fixture();
    const link = await openAndroidSerial(selected, target);
    try {
      expect(plugin.requestPermission).toHaveBeenCalledExactlyOnceWith({ deviceId: 'dev_1' });
      expect(plugin.open).toHaveBeenCalledExactlyOnceWith({ deviceId: 'dev_1', portNum: 0 });
      expect(plugin.setDTR).toHaveBeenCalledExactlyOnceWith({ portId: 'port_1', value: false });
      expect(plugin.setRTS).toHaveBeenCalledExactlyOnceWith({ portId: 'port_1', value: false });
      expect(plugin.setFlowControl).toHaveBeenCalledExactlyOnceWith({ portId: 'port_1', mode: 'none' });
      expect(plugin.startReading).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ portId: 'port_1', readTimeout: 0 }));
      const receive = vi.fn();
      link.setReceiver(receive);
      expect(receive).toHaveBeenCalledExactlyOnceWith(Uint8Array.of(0, 255, 10));
      await link.write(Uint8Array.of(0, 255, 10));
      expect(plugin.write).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ portId: 'port_1', data: 'AP8K' }));
    } finally { await link.close(); }
    expect(plugin.close).toHaveBeenCalledExactlyOnceWith({ portId: 'port_1' });
  });

  it('does not open after a denied permission', async () => {
    const { plugin, target } = fixture(false);
    await expect(openAndroidSerial(selected, target)).rejects.toThrow(/permission denied/i);
    expect(plugin.open).not.toHaveBeenCalled();
  });

  it('does not open when permission arrives after pairing was canceled', async () => {
    const { plugin, target, events } = fixture();
    const controller = new AbortController();
    let grant!: (value: { granted: boolean }) => void;
    plugin.requestPermission.mockImplementation(() => new Promise((resolve) => { grant = resolve; }));
    const opening = openAndroidSerial(selected, target, controller.signal);
    const rejected = expect(opening).rejects.toThrow(/open canceled/i);
    await vi.waitFor(() => expect(plugin.requestPermission).toHaveBeenCalledTimes(1));
    controller.abort();
    grant({ granted: true });
    await rejected;
    await vi.waitFor(() => expect(events.size).toBe(0));
    expect(plugin.hasPermission).not.toHaveBeenCalled();
    expect(plugin.open).not.toHaveBeenCalled();
  });

  it('rejects unsupported adapter settings and closes the partially configured port', async () => {
    const { plugin, target } = fixture();
    await expect(openAndroidSerial({ ...selected, flowControl: 'software' }, target)).rejects.toThrow(/flow control/i);
    expect(plugin.startReading).not.toHaveBeenCalled();
    expect(plugin.close).toHaveBeenCalledExactlyOnceWith({ portId: 'port_1' });
  });

  it('ignores other identities, reports detach, and removes all generation listeners', async () => {
    const { target, emit, events, removals } = fixture();
    const link = await openAndroidSerial(selected, target);
    const oldData = events.get('data');
    const receiver = vi.fn();
    const lost = vi.fn();
    link.setReceiver(receiver);
    receiver.mockClear();
    emit('detached', { deviceId: 'other' });
    emit('error', { portId: 'other', message: 'other' });
    link.setDisconnectHandler(lost);
    expect(lost).not.toHaveBeenCalled();
    emit('detached', { deviceId: 'dev_1' });
    oldData?.({ portId: 'port_1', data: 'YQ==' });
    expect(lost).toHaveBeenCalledTimes(1);
    expect(receiver).not.toHaveBeenCalled();
    await link.close();
    expect(removals.mock.calls.flat().sort()).toEqual(['data', 'detached', 'error']);
  });
});
