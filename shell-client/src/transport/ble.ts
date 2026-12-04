import { BleClient, BluetoothLe, hexStringToDataView } from '@capacitor-community/bluetooth-le';
import type { PluginListenerHandle } from '@capacitor/core';
import { ByteTransport, deadline, exclusiveBackend } from './transport';
import type { Transport } from './transport';
import { manufacturerScanFilter, type ManufacturerData } from './manufacturer-data';

const SERVICE = '0000ffe0-0000-1000-8000-00805f9b34fb';
const WRITE = '0000ffe1-0000-1000-8000-00805f9b34fb';
const NOTIFY = '0000ffe2-0000-1000-8000-00805f9b34fb';
const CHUNK = 20;
const PACE_MS = 3;
const WEB_GATT_RETRY_MS = [400, 1_200, 2_800] as const;
const NATIVE_IO_TIMEOUT_MS = 3_000;
const NATIVE_DISCONNECT_RETRY_TIMEOUT_MS = 12_000;
const acquire = exclusiveBackend('Bluetooth LE');
let pendingAndroidDisconnect: { deviceId: string; release: () => void } | undefined;

async function acquireAndroidBle(): Promise<() => void> {
  const pending = pendingAndroidDisconnect;
  if (!pending) return acquire();

  // The retry owns the old lease until native cleanup is confirmed. A second
  // opener cannot start another retry or enter the chooser while it is running.
  pendingAndroidDisconnect = undefined;
  const retry = Promise.resolve().then(() => BleClient.disconnect(pending.deviceId));
  try {
    await deadline(retry, NATIVE_DISCONNECT_RETRY_TIMEOUT_MS, 'Retry Android Bluetooth LE disconnect');
  } catch (cause) {
    // If only the JS deadline expired, leave the lease held until the retry settles.
    void retry.then(pending.release, () => { pendingAndroidDisconnect = pending; });
    throw cause;
  }
  return pending.release;
}

function webBluetooth(): Bluetooth | undefined {
  if (globalThis.isSecureContext === false || typeof navigator === 'undefined') return;
  return navigator.bluetooth;
}

export function hasWebBle(): boolean { return typeof webBluetooth()?.requestDevice === 'function'; }

async function writeChunks(link: ByteTransport, bytes: Uint8Array, send: (part: Uint8Array<ArrayBuffer>) => Promise<void>): Promise<void> {
  for (let pos = 0; pos < bytes.length; pos += CHUNK) {
    link.ensureOpen();
    await send(new Uint8Array(bytes.subarray(pos, pos + CHUNK)));
    await new Promise<void>((resolve) => setTimeout(resolve, PACE_MS));
  }
}

export async function openWebBle(manufacturerData?: ManufacturerData): Promise<Transport> {
  const bluetooth = webBluetooth();
  if (!bluetooth) throw new Error('Web Bluetooth requires a supported browser and a secure context');
  const release = acquire();
  let device: BluetoothDevice;
  try {
    // The pinned Capacitor Web bridge lazy-loads its implementation. A cold
    // dynamic import can drain transient activation, so invoke the browser
    // chooser here instead. FFE0 need not appear in the advertising payload.
    device = await bluetooth.requestDevice(manufacturerData === undefined
      ? { acceptAllDevices: true, optionalServices: [SERVICE] }
      : { filters: [{ manufacturerData: [manufacturerScanFilter(manufacturerData)] }], optionalServices: [SERVICE] });
  } catch (cause) { release(); throw cause; }
  const gatt = device.gatt;
  if (!gatt) { release(); throw new Error('Selected Bluetooth device has no GATT server'); }

  let tx: BluetoothRemoteGATTCharacteristic | undefined;
  let rx: BluetoothRemoteGATTCharacteristic | undefined;
  let setup: Promise<void> = Promise.resolve();
  let setupDone = false;
  let subscriptionStarted = false;
  const disconnected = () => {
    if (subscriptionStarted) link.fail(new Error('Bluetooth LE device disconnected'));
  };
  const receive = () => {
    const value = rx?.value;
    if (value) link.receive(new Uint8Array(value.buffer, value.byteOffset, value.byteLength));
  };
  const link: ByteTransport = new ByteTransport('ble', device.name || 'Bluetooth LE device', device.id, (bytes) => {
    const characteristic = tx;
    if (!characteristic) throw new Error('BLE write characteristic unavailable');
    return writeChunks(link, bytes, (part) => characteristic.properties.writeWithoutResponse ?
      characteristic.writeValueWithoutResponse(part) : characteristic.writeValueWithResponse(part));
  }, async () => {
    device.removeEventListener('gattserverdisconnected', disconnected);
    rx?.removeEventListener('characteristicvaluechanged', receive);
    gatt.disconnect();
    if (!setupDone) {
      await setup.catch(() => {});
      // An uncancellable browser operation may have completed after the first disconnect.
      gatt.disconnect();
    }
    release();
  });

  device.addEventListener('gattserverdisconnected', disconnected);
  setup = (async () => {
    for (let attempt = 0; ; attempt++) {
      link.ensureOpen();
      try {
        const server = await gatt.connect();
        link.ensureOpen();
        const service = await server.getPrimaryService(SERVICE);
        link.ensureOpen();
        tx = await service.getCharacteristic(WRITE);
        link.ensureOpen();
        rx = await service.getCharacteristic(NOTIFY);
        link.ensureOpen();
        if (!tx.properties.write && !tx.properties.writeWithoutResponse) throw new Error('FFE1 does not accept writes');
        if (!rx.properties.notify && !rx.properties.indicate) throw new Error('FFE2 does not support notifications');
        subscriptionStarted = true;
        rx.addEventListener('characteristicvaluechanged', receive);
        await rx.startNotifications();
        return;
      } catch (cause) {
        const backoff = WEB_GATT_RETRY_MS[attempt];
        // Windows may still be tearing down the last link when the selected
        // device reappears. Retry only discovery on that exact device, before
        // subscribing can enqueue any bytes; never retry a BPM1 failure here.
        if (subscriptionStarted || backoff === undefined || !(cause instanceof DOMException && cause.name === 'NetworkError')) throw cause;
        link.ensureOpen();
        gatt.disconnect();
        await new Promise<void>((resolve) => setTimeout(resolve, backoff));
      }
    }
  })().finally(() => { setupDone = true; });
  try {
    await deadline(setup, 18_000, 'Connect to Web Bluetooth device');
    link.ensureOpen();
    return link;
  } catch (cause) {
    link.fail(cause);
    if (setupDone) await link.close().catch(() => {});
    throw cause;
  }
}

export async function openAndroidBle(manufacturerData?: ManufacturerData): Promise<Transport> {
  const filter = manufacturerData === undefined ? undefined : manufacturerScanFilter(manufacturerData);
  const release = await acquireAndroidBle();
  let device: Awaited<ReturnType<typeof BleClient.requestDevice>>;
  let pending: Promise<unknown> = Promise.resolve();
  try {
    await deadline(pending = BleClient.initialize(), 60_000, 'Initialize Android Bluetooth LE');
    // Use the native chooser, not paired-device enumeration or an automatic open.
    // The Android plugin requires a prefix; a zero-byte prefix matches company ID alone.
    const chooser = filter === undefined ? BleClient.requestDevice() : BleClient.requestDevice({
      manufacturerData: [{ ...filter, dataPrefix: filter.dataPrefix ?? new Uint8Array(0) }],
    });
    device = await deadline(pending = chooser, 75_000, 'Choose Android Bluetooth LE device');
  } catch (cause) {
    // A timed-out native prompt still owns the backend until it settles. Its
    // eventual result is discarded and must not open a link.
    void pending.then(release, release);
    throw cause;
  }
  const { deviceId } = device;
  const options = { deviceId, service: SERVICE, characteristic: NOTIFY };
  const listeners: PluginListenerHandle[] = [];
  let connecting = false;
  let withoutResponse = false;
  let setup: Promise<void> = Promise.resolve();
  let setupDone = false;
  let sending: Promise<void> | undefined;
  const link = new ByteTransport('ble', device.name || 'Bluetooth LE device', deviceId, (bytes) => {
    sending = writeChunks(link, bytes, (part) => {
      const value = new DataView(part.buffer, part.byteOffset, part.byteLength);
      const write = withoutResponse ? BleClient.writeWithoutResponse : BleClient.write;
      return write.call(BleClient, deviceId, SERVICE, WRITE, value, { timeout: NATIVE_IO_TIMEOUT_MS });
    });
    return sending;
  }, async () => {
    await setup.catch(() => {});
    await sending?.catch(() => {});
    let disconnected = false;
    try {
      if (connecting) await BleClient.disconnect(deviceId);
      disconnected = true;
    } finally {
      await Promise.allSettled(listeners.map(async (handle) => handle.remove()));
      // In the pinned Android plugin, disconnect timeout rejects without
      // closing GATT. Retry the same device before allowing a new connection.
      if (disconnected) release();
      else pendingAndroidDisconnect = { deviceId, release };
    }
  });

  setup = (async () => {
    // Own removable handles. BleClient.connect's convenience callback remains
    // registered after disconnect in the pinned release.
    listeners.push(await BluetoothLe.addListener(`disconnected|${deviceId}`, () => {
      link.fail(new Error('Bluetooth LE device disconnected'));
    }));
    link.ensureOpen();
    connecting = true;
    await BleClient.connect(deviceId, undefined, { timeout: 14_000, skipDescriptorDiscovery: true });
    link.ensureOpen();
    const services = await BleClient.getServices(deviceId);
    link.ensureOpen();
    const characteristics = services.find((service) => service.uuid.toLowerCase() === SERVICE)?.characteristics;
    const tx = characteristics?.find((characteristic) => characteristic.uuid.toLowerCase() === WRITE);
    const rx = characteristics?.find((characteristic) => characteristic.uuid.toLowerCase() === NOTIFY);
    if (!tx || (!tx.properties.write && !tx.properties.writeWithoutResponse)) throw new Error('FFE1 write characteristic unavailable');
    if (!rx || (!rx.properties.notify && !rx.properties.indicate)) throw new Error('FFE2 notify characteristic unavailable');
    withoutResponse = tx.properties.writeWithoutResponse;
    listeners.push(await BluetoothLe.addListener(`notification|${deviceId}|${SERVICE}|${NOTIFY}`, ({ value }) => {
      try {
        if (typeof value !== 'string' || value.length > 2048 || !/^(?:[0-9a-fA-F]{2})*$/.test(value)) {
          throw new Error('Invalid Android BLE notification');
        }
        const view = hexStringToDataView(value);
        link.receive(new Uint8Array(view.buffer, view.byteOffset, view.byteLength));
      } catch (cause) { link.fail(cause); }
    }));
    link.ensureOpen();
    await BluetoothLe.startNotifications({ ...options, timeout: NATIVE_IO_TIMEOUT_MS });
  })().finally(() => { setupDone = true; });
  try {
    await deadline(setup, 20_000, 'Connect to Android Bluetooth LE device');
    link.ensureOpen();
    return link;
  } catch (cause) {
    link.fail(cause);
    if (setupDone) await link.close().catch(() => {});
    throw cause;
  }
}
