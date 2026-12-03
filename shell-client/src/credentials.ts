const VERSION = 1;
const KDF = 'PBKDF2-SHA256';
const CIPHER = 'AES-256-GCM';
const DEFAULT_ITERATIONS = 600_000;
const MAX_ITERATIONS = 1_200_000;
const SALT_BYTES = 16;
const IV_BYTES = 12;
const TAG_BITS = 128;
const PSK_BYTES = 32;
const DB_NAME = 'shell-client-credentials';
const DB_SCHEMA_VERSION = 1;
const OBJECT_STORE = 'credentials';
const encoder = new TextEncoder();

type Bytes = Uint8Array<ArrayBuffer>;

export interface CredentialMetadata {
  name: string;
  uid?: string;
}

export interface CredentialRecord extends CredentialMetadata {
  version: typeof VERSION;
  kdf: typeof KDF;
  cipher: typeof CIPHER;
  iterations: number;
  salt: Bytes;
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
  return typeof name === 'string' && name.length <= 128 && name.trim() !== '' &&
    !/[\u0000-\u001f\u007f-\u009f\u2028\u2029\ud800-\udfff]/u.test(name);
}

function checkName(name: string): void {
  if (!validName(name)) throw new Error('Invalid credential name.');
}

function checkPassword(password: string): void {
  if (typeof password !== 'string' || password.length === 0 || password.length > 1024 ||
      /[\ud800-\udfff]/u.test(password)) {
    throw new Error('Invalid unlock password.');
  }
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

function metadataOf({ name, uid }: CredentialMetadata): CredentialMetadata {
  return uid === undefined ? { name } : { name, uid };
}

function sizedBytes(value: unknown, length: number): value is Bytes {
  return value instanceof Uint8Array && value.buffer instanceof ArrayBuffer && value.byteLength === length;
}

function isRecord(value: unknown): value is CredentialRecord {
  if (typeof value !== 'object' || value === null) return false;
  const record = value as Partial<CredentialRecord>;
  const { uid, iterations } = record;
  return validName(record.name) && (uid === undefined || (isHex(uid, 24) && uid === uid.toLowerCase())) &&
    record.version === VERSION && record.kdf === KDF && record.cipher === CIPHER &&
    typeof iterations === 'number' && Number.isInteger(iterations) &&
    iterations >= DEFAULT_ITERATIONS && iterations <= MAX_ITERATIONS &&
    sizedBytes(record.salt, SALT_BYTES) && sizedBytes(record.iv, IV_BYTES) &&
    sizedBytes(record.ciphertext, PSK_BYTES + TAG_BITS / 8);
}

type RecordHeader = Omit<CredentialRecord, 'ciphertext'>;

function gcmParams(record: RecordHeader): AesGcmParams {
  // V1 AAD: a UTF-8 JSON tuple with fixed order and an explicit marker for absent UID.
  const additionalData = encoder.encode(JSON.stringify([
    DB_NAME, record.version, record.name, record.uid ?? null, record.kdf, record.iterations,
    record.cipher, [...record.salt], [...record.iv],
  ]));
  return { name: 'AES-GCM', iv: record.iv, additionalData, tagLength: TAG_BITS };
}

function requireCrypto(): Crypto {
  const crypto = globalThis.crypto;
  if (!crypto?.subtle) throw new Error('Credential encryption requires Web Crypto in a secure context.');
  return crypto;
}

async function deriveKey(subtle: SubtleCrypto, password: string, record: RecordHeader, usage: KeyUsage): Promise<CryptoKey> {
  const passwordBytes = encoder.encode(password);
  let seed: CryptoKey;
  try {
    seed = await subtle.importKey('raw', passwordBytes, 'PBKDF2', false, ['deriveKey']);
  } finally {
    passwordBytes.fill(0);
  }
  return subtle.deriveKey(
    { name: 'PBKDF2', hash: 'SHA-256', salt: record.salt, iterations: record.iterations },
    seed, { name: 'AES-GCM', length: 256 }, false, [usage],
  );
}

async function encrypt(metadata: CredentialMetadata, psk: Bytes, password: string): Promise<CredentialRecord> {
  const crypto = requireCrypto();
  const header: RecordHeader = {
    ...metadata, version: VERSION, kdf: KDF, cipher: CIPHER, iterations: DEFAULT_ITERATIONS,
    salt: crypto.getRandomValues(new Uint8Array(SALT_BYTES)),
    iv: crypto.getRandomValues(new Uint8Array(IV_BYTES)),
  };
  const key = await deriveKey(crypto.subtle, password, header, 'encrypt');
  const ciphertext = new Uint8Array(await crypto.subtle.encrypt(gcmParams(header), key, psk));
  return { ...header, ciphertext };
}

async function decrypt(record: CredentialRecord, password: string): Promise<Bytes> {
  checkPassword(password);
  const { subtle } = requireCrypto();
  const key = await deriveKey(subtle, password, record, 'decrypt');
  try {
    return new Uint8Array(await subtle.decrypt(gcmParams(record), key, record.ciphertext));
  } catch {
    throw new Error('Wrong password or damaged credential.');
  }
}

function sameBytes(left: Bytes, right: Bytes): boolean {
  return left.every((byte, i) => byte === right[i]);
}

function sameRecord(before: CredentialRecord, current: unknown): boolean {
  return isRecord(current) && before.name === current.name && before.uid === current.uid &&
    before.version === current.version && before.kdf === current.kdf && before.cipher === current.cipher &&
    before.iterations === current.iterations && sameBytes(before.salt, current.salt) &&
    sameBytes(before.iv, current.iv) && sameBytes(before.ciphertext, current.ciphertext);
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
    return { ...record, salt: record.salt.slice(), iv: record.iv.slice(), ciphertext: record.ciphertext.slice() };
  }

  async #add(metadata: CredentialMetadata, psk: Bytes, password: string): Promise<void> {
    let record: CredentialRecord;
    try {
      record = await encrypt(metadata, psk, password);
    } finally {
      psk.fill(0);
    }
    if (!await this.#store.add(record)) throw new Error('A credential with that name already exists.');
  }

  async #save(before: CredentialRecord, after?: CredentialRecord): Promise<void> {
    if (!await this.#store.compareAndSwap(before, after)) {
      throw new Error('Credential changed during the operation. Try again.');
    }
  }

  async generate(name: string, password: string, uid?: string): Promise<void> {
    checkName(name);
    checkPassword(password);
    const metadata = metadataOf({ name, uid: canonicalUid(uid) });
    const psk = requireCrypto().getRandomValues(new Uint8Array(PSK_BYTES));
    await this.#add(metadata, psk, password);
  }

  async import(name: string, pskHex: string, password: string, uid?: string): Promise<void> {
    checkName(name);
    checkPassword(password);
    const metadata = metadataOf({ name, uid: canonicalUid(uid) });
    await this.#add(metadata, decodePsk(pskHex), password);
  }

  async replace(name: string, pskHex: string, password: string, uid?: string): Promise<void> {
    const newUid = canonicalUid(uid);
    const psk = decodePsk(pskHex);
    let before: CredentialRecord;
    let after: CredentialRecord;
    try {
      before = await this.#get(name);
      (await decrypt(before, password)).fill(0);
      after = await encrypt(metadataOf({ name, uid: newUid ?? before.uid }), psk, password);
    } finally {
      psk.fill(0);
    }
    await this.#save(before, after);
  }

  /** The returned PSK belongs to the caller, who should clear it when no longer needed. */
  async unlock(name: string, password: string): Promise<{ psk: Uint8Array; uid?: string }> {
    const record = await this.#get(name);
    const psk = await decrypt(record, password);
    return record.uid === undefined ? { psk } : { psk, uid: record.uid };
  }

  async changePassword(name: string, oldPassword: string, newPassword: string): Promise<void> {
    checkPassword(newPassword);
    const before = await this.#get(name);
    const psk = await decrypt(before, oldPassword);
    let after: CredentialRecord;
    try {
      after = await encrypt(metadataOf(before), psk, newPassword);
    } finally {
      psk.fill(0);
    }
    await this.#save(before, after);
  }

  /** Metadata for display only; use the authenticated UID returned by unlock for device binding. */
  async list(): Promise<CredentialMetadata[]> {
    return (await this.#store.list()).filter(isRecord).map(metadataOf)
      .sort((a, b) => a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
  }

  async delete(name: string, password: string): Promise<void> {
    const before = await this.#get(name);
    (await decrypt(before, password)).fill(0);
    await this.#save(before);
  }
}
