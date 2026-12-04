/** Optional BLE advertisement selector. This is discovery, not device identity. */
export interface ManufacturerData {
  companyIdentifier: number;
  dataPrefix?: string;
  mask?: string;
}

export class ManufacturerDataFieldError extends Error {
  constructor(readonly field: keyof ManufacturerData, message: string) { super(message); }
}

function hexBytes(value: unknown, field: 'dataPrefix' | 'mask'): string | undefined {
  if (value === undefined) return undefined;
  if (typeof value !== 'string' || !value.length || value.length % 2 !== 0 || /[^0-9a-f]/i.test(value)) {
    throw new ManufacturerDataFieldError(field, 'Enter hexadecimal bytes as consecutive pairs of digits.');
  }
  return value.toLowerCase();
}

export function canonicalManufacturerData(value: unknown): ManufacturerData {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new Error('Manufacturer data must be an object.');
  }
  if (Object.keys(value).some((key) => key !== 'companyIdentifier' && key !== 'dataPrefix' && key !== 'mask')) {
    throw new Error('Unknown manufacturer data field.');
  }
  const { companyIdentifier, dataPrefix, mask } = value as Partial<ManufacturerData>;
  if (typeof companyIdentifier !== 'number' || !Number.isInteger(companyIdentifier) ||
      companyIdentifier < 0 || companyIdentifier > 0xffff) {
    throw new ManufacturerDataFieldError('companyIdentifier', 'Company Identifier must be an integer from 0 to 65535.');
  }
  const prefix = hexBytes(dataPrefix, 'dataPrefix');
  const canonicalMask = hexBytes(mask, 'mask');
  if (canonicalMask !== undefined && canonicalMask.length !== prefix?.length) {
    throw new ManufacturerDataFieldError('mask', 'Mask must have the same number of bytes as Data Prefix.');
  }
  return { companyIdentifier, ...(prefix && { dataPrefix: prefix }), ...(canonicalMask && { mask: canonicalMask }) };
}

function decode(hex: string): Uint8Array<ArrayBuffer> {
  const bytes = new Uint8Array(hex.length / 2);
  for (let i = 0; i < bytes.length; i++) bytes[i] = Number.parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  return bytes;
}

export function manufacturerScanFilter(value: ManufacturerData) {
  const { companyIdentifier, dataPrefix, mask } = canonicalManufacturerData(value);
  return { companyIdentifier, ...(dataPrefix && { dataPrefix: decode(dataPrefix) }), ...(mask && { mask: decode(mask) }) };
}
