import { Capacitor } from '@capacitor/core';
import { hasWebBle, openAndroidBle, openWebBle } from './ble';
import { listAndroidSerial, openAndroidSerial } from './serial-android';
import type { SerialSettings } from './serial-settings';
import { hasWebSerial, listWebSerial, openWebSerial } from './serial-web';
import type { Transport } from './transport';
import type { ManufacturerData } from './manufacturer-data';

export { defaultSerialSettings } from './serial-settings';
export type { SerialSettings } from './serial-settings';
export type { Transport } from './transport';

export function capabilities(): { ble: boolean; serial: boolean } {
  const platform = Capacitor.getPlatform();
  if (platform === 'android') {
    return { ble: Capacitor.isPluginAvailable('BluetoothLe'), serial: Capacitor.isPluginAvailable('UsbSerial') };
  }
  return platform === 'web' ? { ble: hasWebBle(), serial: hasWebSerial() } : { ble: false, serial: false };
}

export async function devices(): Promise<string[]> {
  if (!capabilities().serial) return [];
  const choices = serialPortChoices();
  return choices ? (await choices).map(({ id, label }) => `${id}: ${label}`) : listWebSerial();
}

// Web selects through its own picker; Android requires an attachment ID.
export function serialPortChoices() {
  if (Capacitor.getPlatform() === 'android') return listAndroidSerial();
}

export async function openBle(manufacturerData?: ManufacturerData): Promise<Transport> {
  if (!capabilities().ble) throw new Error('Bluetooth LE is unavailable on this platform');
  return Capacitor.getPlatform() === 'android' ? openAndroidBle(manufacturerData) : openWebBle(manufacturerData);
}

export async function openSerial(options: SerialSettings, signal?: AbortSignal): Promise<Transport> {
  if (!capabilities().serial) throw new Error('Serial is unavailable on this platform');
  return Capacitor.getPlatform() === 'android' ? openAndroidSerial(options, undefined, signal) : openWebSerial(options, signal);
}
