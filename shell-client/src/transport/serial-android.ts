import { UsbSerial } from '@leeskies/capacitor-usb-serial';
import type { FlowControl, PortRef, SerialDeviceInfo, UsbSerialPlugin } from '@leeskies/capacitor-usb-serial';
import type { PluginListenerHandle } from '@capacitor/core';
import { validateSerialSettings } from './serial-settings';
import type { SerialSettings } from './serial-settings';
import { ByteTransport, deadline, exclusiveBackend } from './transport';
import type { Transport } from './transport';

const acquire = exclusiveBackend('Android USB Serial');
const NATIVE_WRITE_TIMEOUT_MS = 3_000;
const drivers = new Set(['CdcAcmSerialDriver', 'Ch34xSerialDriver', 'Cp21xxSerialDriver', 'FtdiSerialDriver']);

function deviceLabel(device: SerialDeviceInfo): string {
  const hex = (n: number) => n.toString(16).padStart(4, '0');
  return `Android USB ${hex(device.vendorId)}:${hex(device.productId)} (${device.driverType})`;
}

export async function listAndroidSerial(usb: UsbSerialPlugin = UsbSerial): Promise<{ id: string; label: string }[]> {
  const { devices } = await deadline(usb.listDevices(), 8_000, 'List Android USB devices');
  return devices.map((device) => ({ id: device.deviceId, label: deviceLabel(device) }));
}

function encode(bytes: Uint8Array): string {
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}

export async function openAndroidSerial(settings: SerialSettings, usb: UsbSerialPlugin = UsbSerial,
                                        signal?: AbortSignal): Promise<Transport> {
  signal?.throwIfAborted();
  settings = { ...settings };
  validateSerialSettings(settings);
  const { deviceId, baudRate, dataBits, stopBits, parity, flowControl, dtr, rts } = settings;
  if (deviceId === undefined) throw new Error('Android USB Serial requires an explicit device ID from devices');
  const release = acquire();
  let selected: SerialDeviceInfo;
  try {
    const { devices } = await deadline(usb.listDevices(), 8_000, 'List Android USB devices');
    signal?.throwIfAborted();
    const found = devices.find((candidate) => candidate.deviceId === deviceId);
    if (!found) throw new Error(`Android USB serial device ${deviceId} is not connected`);
    if (found.portCount !== 1 || !drivers.has(found.driverType)) {
      throw new Error('Unsupported Android USB serial adapter: select a supported single-port CDC, CH340, CP210x or FTDI device');
    }
    selected = found;
  } catch (cause) { release(); throw cause; }

  const listeners: PluginListenerHandle[] = [];
  let port: PortRef | undefined;
  let setup: Promise<void> = Promise.resolve();
  let setupDone = false;
  const link = new ByteTransport('serial', deviceLabel(selected), deviceId, async (bytes) => {
    if (!port) throw new Error('Android USB serial port unavailable');
    // While reading, 0.2.0 confirms acceptance into its bounded native queue,
    // not wire delivery. Native USB write failures arrive as stream errors.
    const result = await usb.write({ ...port, data: encode(bytes), timeout: NATIVE_WRITE_TIMEOUT_MS });
    if (result.bytesWritten !== bytes.length) throw new Error('Android USB Serial reported a partial write');
  }, async () => {
    signal?.removeEventListener('abort', onAbort);
    await setup.catch(() => {});
    const removal = Promise.allSettled(listeners.map((handle) => handle.remove()));
    try {
      if (port) {
        await usb.close(port).catch((cause: unknown) => {
          // Detach may have already reaped this exact native handle.
          const code = cause && typeof cause === 'object' && 'code' in cause ? cause.code : undefined;
          if (code !== 'PORT_NOT_OPEN' && code !== 'DEVICE_DISCONNECTED') throw cause;
        });
      }
    } finally { await removal; }
    release();
  });
  const onAbort = () => link.fail(new Error('Android USB Serial open canceled'));
  signal?.addEventListener('abort', onAbort, { once: true });

  setup = (async () => {
    listeners.push(await usb.addListener('detached', (evt) => {
      if (evt.deviceId === deviceId) link.fail(new Error('Android USB serial device disconnected'));
    }));
    link.ensureOpen();
    if (!selected.hasPermission) await usb.requestPermission({ deviceId });
    link.ensureOpen();
    // 0.2.0 uses an immutable PendingIntent: the callback extras can report
    // false even after the system granted access. Only UsbManager is authoritative.
    const { granted } = await usb.hasPermission({ deviceId });
    if (!granted) throw new Error('Android USB device permission denied');
    link.ensureOpen();
    port = await usb.open({ deviceId, portNum: 0 });
    link.ensureOpen();

    const control = await usb.getSupportedControlLines(port);
    link.ensureOpen();
    if (dtr && !control.dtr) throw new Error('Selected Android USB adapter does not support DTR');
    if (rts && !control.rts) throw new Error('Selected Android USB adapter does not support RTS');
    if (control.dtr) await usb.setDTR({ ...port, value: false });
    link.ensureOpen();
    if (control.rts) await usb.setRTS({ ...port, value: false });
    link.ensureOpen();
    await usb.setParameters({ ...port, baudRate, dataBits, stopBits, parity });
    link.ensureOpen();
    const { modes } = await usb.getSupportedFlowControl(port);
    link.ensureOpen();
    // Inline XON/XOFF is handled by the driver/hardware; the separate CP210x
    // XON/XOFF mode requires polling getXON and is not supported by this stream.
    const mode: FlowControl = flowControl === 'hardware' ? 'rts_cts' : flowControl === 'software' ? 'xon_xoff_inline' : 'none';
    if (!modes.includes(mode)) throw new Error(`Selected Android USB adapter does not support ${flowControl} flow control`);
    await usb.setFlowControl({ ...port, mode });
    link.ensureOpen();
    if (dtr) await usb.setDTR({ ...port, value: true });
    link.ensureOpen();
    if (rts) await usb.setRTS({ ...port, value: true });
    link.ensureOpen();

    const portId = port.portId;
    listeners.push(await usb.addListener('data', (evt) => {
      if (evt.portId !== portId) return;
      try {
        if (evt.data.length > 128 * 1024) throw new Error('Android USB Serial received an oversized payload');
        link.receive(Uint8Array.from(atob(evt.data), (char) => char.charCodeAt(0)));
      } catch (cause) { link.fail(cause); }
    }));
    link.ensureOpen();
    listeners.push(await usb.addListener('error', (evt) => {
      if (evt.portId === portId) link.fail(new Error(`Android USB Serial: ${evt.message}`));
    }));
    link.ensureOpen();
    // Keep the driver's blocking UsbRequest path: timed bulk reads can lose bytes.
    // The patched bridge retires this stream before closing the port to wake it.
    await usb.startReading({ ...port, readTimeout: 0, writeTimeout: NATIVE_WRITE_TIMEOUT_MS, writeBufferSize: 64 * 1024 });
  })().finally(() => { setupDone = true; });

  try {
    // Includes the Android consent dialog; 'timeout' never turns into a late open.
    await deadline(setup, 60_000, 'Open Android USB serial port');
    link.ensureOpen();
    signal?.removeEventListener('abort', onAbort);
    return link;
  } catch (cause) {
    link.fail(cause);
    if (setupDone) await link.close().catch(() => {});
    throw cause;
  }
}
