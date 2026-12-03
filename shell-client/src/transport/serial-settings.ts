export interface SerialSettings {
  baudRate: number;
  dataBits: 7 | 8;
  stopBits: 1 | 2;
  parity: 'none' | 'even' | 'odd';
  flowControl: 'none' | 'hardware' | 'software';
  dtr: boolean;
  rts: boolean;
  deviceId?: string;
}

export const defaultSerialSettings: Readonly<SerialSettings> = Object.freeze({
  baudRate: 115200, dataBits: 8, stopBits: 1, parity: 'none', flowControl: 'none', dtr: false, rts: false,
});

export function validateSerialSettings(settings: SerialSettings): void {
  if (!Number.isInteger(settings.baudRate) || settings.baudRate < 1 || settings.baudRate > 0x7fffffff) {
    throw new Error('Invalid serial baud rate');
  }
  if (settings.dataBits !== 7 && settings.dataBits !== 8) throw new Error('Serial data bits must be 7 or 8');
  if (settings.stopBits !== 1 && settings.stopBits !== 2) throw new Error('Serial stop bits must be 1 or 2');
  if (!['none', 'even', 'odd'].includes(settings.parity)) throw new Error('Unsupported serial parity');
  if (!['none', 'hardware', 'software'].includes(settings.flowControl)) throw new Error('Unsupported serial flow control');
  if (typeof settings.dtr !== 'boolean' || typeof settings.rts !== 'boolean') throw new Error('Invalid serial line state');
  if (settings.flowControl === 'hardware' && settings.rts) throw new Error('Manual RTS is unavailable with hardware flow control');
  if (settings.deviceId !== undefined && !settings.deviceId.trim()) throw new Error('Empty serial device ID');
}
