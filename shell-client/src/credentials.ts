import { canonicalManufacturerData, type ManufacturerData } from './transport/manufacturer-data';

const VERSION = 3;
const PROFILE_VERSION = 1;
const IV_BYTES = 12;
const TAG_BITS = 128;
const PSK_BYTES = 32;
// Earlier stores use different authenticated data. Leave them intact.
const DB_NAME = 'shell-client-credentials-v3';
const DB_SCHEMA_VERSION = 1;
const OBJECT_STORE = 'credentials';
const encoder = new TextEncoder();
export const CREDENTIAL_NAME_MAX = 128;
export const PROFILE_EDIT_STALE = 'Profile changed since the editor opened. Reopen it and try again.';
const PROFILE_CONNECT_STALE = 'Profile changed while connecting. Reopen Connect BLE and select it again.';

type Bytes = Uint8Array<ArrayBuffer>;

export interface CredentialMetadata {
  name: string;
  uid?: string;
  manufacturerData?: ManufacturerData;
}

export interface CredentialSelection extends CredentialMetadata {
  readonly revision: string;
}

export interface CredentialRecord extends CredentialMetadata {
  version: typeof VERSION;
  key: CryptoKey;
  iv: Bytes;
  ciphertext: Bytes;
}

/** Persistence receives only encrypted records. Conditional mutations must be atomic. */
export interface CredentialStore {
  get(name: string): Promise<unknown>;
  list(): Promise<unknown[]>;
  add(record: CredentialRecord): Promise<boolean>;
  compareAndSwap(before: CredentialRecord, after?: CredentialRecord): Promise<boolean>;
}

function validName(name: unknown): name is string {
  return typeof name === 'string' && name.length <= CREDENTIAL_NAME_MAX && name.trim() !== '' &&
    !/[\u0000-\u001f\u007f-\u009f\u2028\u2029\ud800-\udfff]/u.test(name);
}

function checkName(name: string): void {
  if (!validName(name)) throw new Error('Invalid credential name.');
}

function isHex(value: unknown, length: number): value is string {
  return typeof value === 'string' && value.length === length && !/[^0-9a-f]/i.test(value);
}

export const ZERO_UID_BINDING_ERROR = 'An all-zero UID cannot identify a board. Leave the UID blank for PSK-only authentication.';

function canonicalUid(uid: string | undefined): string | undefined {
  if (uid === undefined) return undefined;
  if (!isHex(uid, 24)) throw new Error('Device UID must contain exactly 24 hexadecimal characters.');
  if (/^0{24}$/.test(uid)) throw new Error(ZERO_UID_BINDING_ERROR);
  return uid.toLowerCase();
}

function decodePsk(pskHex: string): Bytes {
  if (!isHex(pskHex, PSK_BYTES * 2)) throw new Error('PSK must contain exactly 64 hexadecimal characters.');
  const psk = new Uint8Array(PSK_BYTES);
  for (let i = 0; i < psk.length; i++) psk[i] = Number.parseInt(pskHex.slice(i * 2, i * 2 + 2), 16);
  return psk;
}

function metadataOf({ name, uid, manufacturerData }: CredentialMetadata): CredentialMetadata {
  return { name, ...(uid === undefined ? {} : { uid }),
    ...(manufacturerData === undefined ? {} : { manufacturerData: { ...manufacturerData } }) };
}

function sameManufacturerData(a?: ManufacturerData, b?: ManufacturerData): boolean {
  return a?.companyIdentifier === b?.companyIdentifier && a?.dataPrefix === b?.dataPrefix && a?.mask === b?.mask;
}

function validStoredManufacturerData(value: ManufacturerData | undefined): boolean {
  if (value === undefined) return true;
  try { return sameManufacturerData(value, canonicalManufacturerData(value)); }
  catch { return false; }
}

function snapshot(record: CredentialRecord): CredentialRecord {
  return { ...record, iv: record.iv.slice(), ciphertext: record.ciphertext.slice(),
    ...(record.manufacturerData === undefined ? {} : { manufacturerData: { ...record.manufacturerData } }) };
}

function sizedBytes(value: unknown, length: number): value is Bytes {
  return value instanceof Uint8Array && value.buffer instanceof ArrayBuffer && value.byteLength === length;
}

function isRecord(value: unknown): value is CredentialRecord {
  if (typeof value !== 'object' || value === null) return false;
  const record = value as Partial<CredentialRecord>;
  const { uid, key } = record;
  return validName(record.name) && (uid === undefined || (isHex(uid, 24) && uid === uid.toLowerCase() && !/^0{24}$/.test(uid))) &&
    record.version === VERSION && validStoredManufacturerData(record.manufacturerData) &&
    typeof CryptoKey !== 'undefined' && key instanceof CryptoKey &&
    key.type === 'secret' && !key.extractable && key.algorithm.name === 'AES-GCM' &&
    (key.algorithm as AesKeyAlgorithm).length === 256 &&
    key.usages.length === 2 && key.usages.includes('encrypt') && key.usages.includes('decrypt') &&
    sizedBytes(record.iv, IV_BYTES) &&
    sizedBytes(record.ciphertext, PSK_BYTES + TAG_BITS / 8);
}

type RecordHeader = Omit<CredentialRecord, 'ciphertext'>;

function gcmParams(record: RecordHeader): AesGcmParams {
  const filter = record.manufacturerData;
  const additionalData = encoder.encode(JSON.stringify([
    DB_NAME, record.version, record.name, record.uid ?? null,
    filter === undefined ? null : [filter.companyIdentifier, filter.dataPrefix ?? null, filter.mask ?? null],
  ]));
  return { name: 'AES-GCM', iv: record.iv, additionalData, tagLength: TAG_BITS };
}

function requireCrypto(): Crypto {
  const crypto = globalThis.crypto;
  if (!crypto?.subtle) throw new Error('Credential encryption requires Web Crypto in a secure context.');
  return crypto;
}

async function encrypt(metadata: CredentialMetadata, psk: Bytes): Promise<CredentialRecord> {
  const crypto = requireCrypto();
  const header: RecordHeader = {
    ...metadata, version: VERSION,
    key: await crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']),
    iv: crypto.getRandomValues(new Uint8Array(IV_BYTES)),
  };
  const ciphertext = new Uint8Array(await crypto.subtle.encrypt(gcmParams(header), header.key, psk));
  return { ...header, ciphertext };
}

async function decrypt(record: CredentialRecord): Promise<Bytes> {
  const { subtle } = requireCrypto();
  try {
    return new Uint8Array(await subtle.decrypt(gcmParams(record), record.key, record.ciphertext));
  } catch {
    throw new Error('Damaged credential.');
  }
}

function sameBytes(left: Bytes, right: Bytes): boolean {
  return left.every((byte, i) => byte === right[i]);
}

function sameRecord(before: CredentialRecord, current: unknown): boolean {
  // IndexedDB clones CryptoKeys. Each app write seals with a fresh key and IV;
  // compare the sealed bytes, not the identity of the cloned key object.
  return isRecord(current) && before.name === current.name && before.uid === current.uid &&
    sameManufacturerData(before.manufacturerData, current.manufacturerData) &&
    sameBytes(before.iv, current.iv) && sameBytes(before.ciphertext, current.ciphertext);
}

function revisionOf(record: CredentialRecord): string {
  // Each app write seals a new record. No plaintext or wrapping key is retained by the picker.
  return `${record.iv.join(',')}:${record.ciphertext.join(',')}`;
}

class IndexedDbCredentialStore implements CredentialStore {
  #open(): Promise<IDBDatabase> {
    return new Promise((resolve, reject) => {
      let request: IDBOpenDBRequest;
      try {
        request = indexedDB.open(DB_NAME, DB_SCHEMA_VERSION);
      } catch {
        reject(new Error('Credential database is unavailable.'));
        return;
      }
      let blocked = false;
      request.onupgradeneeded = () => {
        if (blocked) request.transaction?.abort();
        else request.result.createObjectStore(OBJECT_STORE, { keyPath: 'name' });
      };
      request.onsuccess = () => {
        const database = request.result;
        database.onversionchange = () => database.close();
        if (blocked) database.close();
        else resolve(database);
      };
      request.onerror = () => reject(new Error('Credential database could not be opened.'));
      request.onblocked = () => {
        blocked = true;
        reject(new Error('Credential database is blocked by another window.'));
      };
    });
  }

  async #transaction<T>(
    mode: IDBTransactionMode,
    enqueue: (store: IDBObjectStore, result: (value: T) => void) => void,
  ): Promise<T> {
    const database = await this.#open();
    try {
      return await new Promise<T>((resolve, reject) => {
        const fail = () => reject(new Error('Credential storage operation failed.'));
        try {
          const tx = database.transaction(OBJECT_STORE, mode);
          let result: T;
          tx.oncomplete = () => resolve(result);
          tx.onabort = fail;
          enqueue(tx.objectStore(OBJECT_STORE), (value) => { result = value; });
        } catch {
          fail();
        }
      });
    } finally {
      database.close();
    }
  }

  get(name: string): Promise<unknown> {
    return this.#transaction('readonly', (store, result) => {
      const request = store.get(name);
      request.onsuccess = () => result(request.result);
    });
  }

  list(): Promise<unknown[]> {
    return this.#transaction('readonly', (store, result) => {
      const request = store.getAll();
      request.onsuccess = () => result(request.result);
    });
  }

  add(record: CredentialRecord): Promise<boolean> {
    return this.#transaction('readwrite', (store, result) => {
      const request = store.add(record);
      request.onsuccess = () => result(true);
      request.onerror = (event) => {
        if (request.error?.name === 'ConstraintError') {
          event.preventDefault();
          result(false);
        }
      };
    });
  }

  compareAndSwap(before: CredentialRecord, after?: CredentialRecord): Promise<boolean> {
    return this.#transaction('readwrite', (store, result) => {
      const read = store.get(before.name);
      read.onsuccess = () => {
        if (!sameRecord(before, read.result)) {
          result(false);
          return;
        }
        // Schedule the write during the request event, while the transaction is active.
        const write = after ? store.put(after) : store.delete(before.name);
        write.onsuccess = () => result(true);
      };
    });
  }
}

export class Credentials {
  readonly #store: CredentialStore;

  constructor(store: CredentialStore = new IndexedDbCredentialStore()) {
    this.#store = store;
  }

  async #get(name: string): Promise<CredentialRecord> {
    checkName(name);
    const record = await this.#store.get(name);
    if (record === undefined) throw new Error('Credential not found.');
    if (!isRecord(record) || record.name !== name) throw new Error('Invalid or unsupported credential format.');
    // Keep operation metadata and the conditional-write baseline stable across crypto awaits.
    return snapshot(record);
  }

  async #add(metadata: CredentialMetadata, psk: Bytes): Promise<void> {
    let record: CredentialRecord;
    try {
      record = await encrypt(metadata, psk);
    } finally {
      psk.fill(0);
    }
    if (!await this.#store.add(record)) throw new Error('A credential with that name already exists.');
  }

  async #withProfileLock<T>(name: string, action: () => Promise<T>, policy: 'required' | 'optional'): Promise<T> {
    const locks = globalThis.navigator?.locks;
    if (!locks) {
      if (policy === 'required') throw new Error('Automatic provisioning requires Web Locks in a secure context.');
      return action();
    }
    return locks.request(`shell-client:profile:${name}`, { mode: 'exclusive', ifAvailable: true }, async (lock) => {
      if (!lock) throw new Error('Profile is busy in another operation. Try again.');
      return action();
    });
  }

  /** Wrap the full board-provisioning operation to protect the Profile until it settles. */
  async withProvisioningLock<T>(name: string, action: () => Promise<T>): Promise<T> {
    checkName(name);
    return this.#withProfileLock(name, action, 'required');
  }

  async #save(before: CredentialRecord, after?: CredentialRecord): Promise<void> {
    await this.#withProfileLock(before.name, async () => {
      if (!await this.#store.compareAndSwap(before, after)) {
        throw new Error('Credential changed during the operation. Try again.');
      }
    }, 'optional');
  }

  async generate(name: string, uid?: string): Promise<void> {
    checkName(name);
    const metadata = metadataOf({ name, uid: canonicalUid(uid) });
    const psk = requireCrypto().getRandomValues(new Uint8Array(PSK_BYTES));
    await this.#add(metadata, psk);
  }

  /** Return the exact newly saved key only after the encrypted record commits. Caller must wipe it. */
  async generateForProvisioning(name: string, uid?: string, manufacturerData?: ManufacturerData): Promise<Uint8Array> {
    checkName(name);
    const filter = manufacturerData === undefined ? undefined : canonicalManufacturerData(manufacturerData);
    const metadata = metadataOf({ name, uid: canonicalUid(uid), manufacturerData: filter });
    const psk = requireCrypto().getRandomValues(new Uint8Array(PSK_BYTES));
    try {
      await this.#add(metadata, psk.slice());
      return psk;
    } catch (error) {
      psk.fill(0);
      throw error;
    }
  }

  async import(name: string, pskHex: string, uid?: string, manufacturerData?: ManufacturerData): Promise<void> {
    await this.#import(name, pskHex, uid, manufacturerData);
  }

  async #import(name: string, pskHex: string, uid: string | undefined, manufacturerData: unknown): Promise<void> {
    checkName(name);
    const filter = manufacturerData === undefined ? undefined : canonicalManufacturerData(manufacturerData);
    const metadata = metadataOf({ name, uid: canonicalUid(uid), manufacturerData: filter });
    await this.#add(metadata, decodePsk(pskHex));
  }

  async importProfile(json: string): Promise<void> {
    let value: unknown;
    try { value = JSON.parse(json); }
    catch { throw new Error('Invalid Profile JSON.'); }
    if (typeof value !== 'object' || value === null || Array.isArray(value)) throw new Error('Invalid Profile JSON.');
    const { version, name, psk, uid, manufacturerData } = value as Record<string, unknown>;
    if (version !== PROFILE_VERSION || !validName(name) || typeof psk !== 'string' ||
        (uid !== undefined && typeof uid !== 'string')) throw new Error('Invalid or unsupported Profile format.');
    await this.#import(name, psk, uid, manufacturerData);
  }

  async exportProfile(name: string): Promise<string> {
    const record = await this.#get(name);
    const psk = await decrypt(record);
    try {
      return JSON.stringify({ version: PROFILE_VERSION, ...metadataOf(record),
        psk: Array.from(psk, (byte) => byte.toString(16).padStart(2, '0')).join('') });
    } finally { psk.fill(0); }
  }

  async replace(name: string, pskHex: string, uid?: string): Promise<void> {
    const newUid = canonicalUid(uid);
    const psk = decodePsk(pskHex);
    let before: CredentialRecord;
    let after: CredentialRecord;
    try {
      before = await this.#get(name);
      (await decrypt(before)).fill(0);
      after = await encrypt(metadataOf({ ...before, uid: newUid ?? before.uid }), psk);
    } finally {
      psk.fill(0);
    }
    await this.#save(before, after);
  }

  async setManufacturerData(name: string, manufacturerData?: ManufacturerData, shown?: CredentialMetadata): Promise<void> {
    const filter = manufacturerData === undefined ? undefined : canonicalManufacturerData(manufacturerData);
    const before = await this.#get(name);
    if (shown && (shown.name !== name || shown.uid !== before.uid ||
                  !sameManufacturerData(shown.manufacturerData, before.manufacturerData))) {
      throw new Error(PROFILE_EDIT_STALE);
    }
    const psk = await decrypt(before);
    let after: CredentialRecord;
    try { after = await encrypt(metadataOf({ ...before, manufacturerData: filter }), psk); }
    finally { psk.fill(0); }
    await this.#save(before, after);
  }

  /** The returned PSK belongs to the caller, who should clear it when no longer needed. */
  async load(name: string, revision?: string): Promise<Omit<CredentialMetadata, 'name'> & { psk: Uint8Array }> {
    const record = await this.#get(name);
    if (revision !== undefined && revisionOf(record) !== revision) throw new Error(PROFILE_CONNECT_STALE);
    const psk = await decrypt(record);
    const { uid, manufacturerData } = metadataOf(record);
    return { psk, uid, manufacturerData };
  }

  async list(): Promise<CredentialMetadata[]> {
    return (await this.listForConnection()).map(metadataOf);
  }

  /** Verify discovery metadata and bind later authentication to the same sealed record. */
  async listForConnection(): Promise<CredentialSelection[]> {
    const profiles: CredentialSelection[] = [];
    for (const value of await this.#store.list()) {
      if (!isRecord(value)) continue;
      const record = snapshot(value);
      try { (await decrypt(record)).fill(0); }
      catch { continue; }
      profiles.push({ ...metadataOf(record), revision: revisionOf(record) });
    }
    return profiles.sort((a, b) => a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
  }

  async delete(name: string): Promise<void> {
    const before = await this.#get(name);
    await this.#save(before);
  }
}
