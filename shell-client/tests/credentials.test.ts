import { describe, expect, it, vi } from 'vitest';
import { Credentials } from '../src/credentials';
import type { CredentialRecord, CredentialStore } from '../src/credentials';

class MemoryStore implements CredentialStore {
  readonly records = new Map<string, CredentialRecord>();

  async get(name: string) {
    return structuredClone(this.records.get(name));
  }

  async list() {
    return structuredClone([...this.records.values()]);
  }

  async add(record: CredentialRecord) {
    if (this.records.has(record.name)) return false;
    this.records.set(record.name, structuredClone(record));
    return true;
  }

  async compareAndSwap(before: CredentialRecord, after?: CredentialRecord) {
    // The stand-in must have a compare-and-write boundary, like the IndexedDB adapter.
    const current = this.records.get(before.name);
    if (!current || JSON.stringify(current) !== JSON.stringify(before)) return false;
    if (after) this.records.set(before.name, structuredClone(after));
    else this.records.delete(before.name);
    return true;
  }
}

const PSK = '2b'.repeat(32);
const UID = '00112233445566778899aabb';

async function importFixture(store = new MemoryStore()) {
  const credentials = new Credentials(store);
  await credentials.import('desk', PSK, UID);
  return { credentials, store };
}

function expectFixturePsk(psk: Uint8Array) {
  try {
    expect(psk.length).toBe(32);
    expect(psk.every((byte) => byte === 0x2b)).toBe(true);
  } finally {
    psk.fill(0);
  }
}

describe('named credentials', () => {
  it('persists a PSK with no local password and reloads it using a non-extractable wrapping key', async () => {
    const store = new MemoryStore();
    await new Credentials(store).import('desk', PSK);
    const record = store.records.get('desk')!;
    expect(record.version).toBe(2);
    const { key } = record;
    expect(key.extractable).toBe(false);
    await expect(crypto.subtle.exportKey('raw', key)).rejects.toThrow();
    expect(record.ciphertext).toHaveLength(48);
    expect(JSON.stringify(record)).not.toContain(PSK);
    const credentials = new Credentials(store);
    expectFixturePsk((await credentials.load('desk')).psk);
    await credentials.delete('desk');
    await expect(credentials.load('desk')).rejects.toThrow('not found');
  });

  it('persists the authenticated UID alongside the encrypted import', async () => {
    const { store } = await importFixture();
    const record = store.records.get('desk')!;
    expect(record).toMatchObject({ name: 'desk', uid: UID, version: 2 });
    expect(Object.keys(record).sort()).toEqual(['ciphertext', 'iv', 'key', 'name', 'uid', 'version']);
    expect(record.iv).toHaveLength(12);
    const credentials = new Credentials(store);
    expect(await credentials.list()).toEqual([{ name: 'desk', uid: UID }]);
    const { psk, uid } = await credentials.load('desk');
    expectFixturePsk(psk);
    expect(uid).toBe(UID);
  });

  it('generates independent 32-byte keys and leaves a duplicate name intact', async () => {
    const store = new MemoryStore();
    const credentials = new Credentials(store);
    await credentials.generate('one');
    await credentials.generate('two');
    await expect(credentials.import('one', PSK)).rejects.toThrow('already exists');
    await expect(credentials.generate('two')).rejects.toThrow('already exists');
    expect(await credentials.list()).toEqual([{ name: 'one' }, { name: 'two' }]);
    const one = await credentials.load('one');
    try {
      const two = await credentials.load('two');
      try {
        expect(one.psk.length).toBe(32);
        expect(two.psk.length).toBe(32);
        expect(one.psk.some((byte, i) => byte !== two.psk[i])).toBe(true);
        expect(one.psk.some((byte) => byte !== 0x2b)).toBe(true);
      } finally {
        two.psk.fill(0);
      }
    } finally {
      one.psk.fill(0);
    }
  });

  it('replaces the PSK without clearing a UID, and accepts an explicit new UID', async () => {
    const { credentials, store } = await importFixture();
    const initial = store.records.get('desk')!;
    await credentials.replace('desk', '4F'.repeat(32));
    const replaced = store.records.get('desk')!;
    expect(replaced.iv).not.toEqual(initial.iv);
    store.records.set('desk', { ...replaced, key: initial.key });
    await expect(credentials.load('desk')).rejects.toThrow('Damaged credential');
    store.records.set('desk', replaced);
    const { psk, uid } = await credentials.load('desk');
    try {
      expect(psk.every((byte) => byte === 0x4f)).toBe(true);
      expect(uid).toBe(UID);
    } finally {
      psk.fill(0);
    }
    const newUid = 'FF112233445566778899AABB';
    await credentials.replace('desk', PSK, newUid);
    const updated = await credentials.load('desk');
    expectFixturePsk(updated.psk);
    expect(updated.uid).toBe(newUid.toLowerCase());
    await expect(credentials.replace('missing', PSK)).rejects.toThrow('not found');
  });

  it('rejects tampered ciphertext, newly claimed or removed UIDs, and record renames', async () => {
    const { credentials, store } = await importFixture();
    const original = store.records.get('desk')!;
    const ciphertext = original.ciphertext.slice();
    ciphertext[0] = ciphertext[0]! ^ 1;
    for (const edited of [
      { ...original, ciphertext },
      { ...original, uid: 'f'.repeat(24) },
      { ...original, uid: undefined },
      { ...original, name: 'other-desk' },
    ]) {
      store.records.set(edited.name, edited);
      await expect(credentials.load(edited.name)).rejects.toThrow('Damaged credential');
      await expect(credentials.replace(edited.name, PSK)).rejects.toThrow('Damaged credential');
    }
  });

  it('returns the UID that was authenticated even if a store shares mutable records', async () => {
    class SharingStore extends MemoryStore {
      override async get(name: string) { return this.records.get(name); }
    }
    const { credentials, store } = await importFixture(new SharingStore());
    const nativeDecrypt = crypto.subtle.decrypt.bind(crypto.subtle);
    const decrypt = vi.spyOn(crypto.subtle, 'decrypt').mockImplementation((...args) => {
      const result = nativeDecrypt(...args);
      store.records.get('desk')!.uid = 'f'.repeat(24);
      return result;
    });
    try {
      const loaded = await credentials.load('desk');
      expectFixturePsk(loaded.psk);
      expect(loaded.uid).toBe(UID);
    } finally {
      decrypt.mockRestore();
    }
  });

  it('rejects legacy records, invalid wrapping keys, and malformed lengths', async () => {
    const { credentials, store } = await importFixture();
    const original = store.records.get('desk')!;
    for (const edited of [
      { ...original, version: 1 },
      { ...original, key: {} },
      { ...original, key: await crypto.subtle.generateKey({ name: 'AES-GCM', length: 256 }, true, ['encrypt', 'decrypt']) },
      { ...original, key: await crypto.subtle.generateKey({ name: 'AES-GCM', length: 128 }, false, ['encrypt', 'decrypt']) },
      { ...original, iv: new Uint8Array(11) },
      { ...original, ciphertext: new Uint8Array(47) },
    ]) {
      // The persistence boundary is untrusted; simulate corrupted storage values.
      store.records.set('desk', edited as CredentialRecord);
      await expect(credentials.load('desk')).rejects.toThrow('Invalid or unsupported credential format');
      expect(await credentials.list()).toEqual([]);
    }
  });

  it('rejects malformed inputs without creating a record', async () => {
    const credentials = new Credentials(new MemoryStore());
    await expect(credentials.import('desk', `${PSK}\n`)).rejects.toThrow('64 hexadecimal characters');
    await expect(credentials.import('desk', PSK, `${UID}\n`)).rejects.toThrow('24 hexadecimal characters');
    await expect(credentials.generate('desk\u001b[2J')).rejects.toThrow('Invalid credential name');
    expect(await credentials.list()).toEqual([]);
  });

  it('rejects all-zero UID bindings without changing existing credentials', async () => {
    const { credentials } = await importFixture();
    const zero = '0'.repeat(24);
    await expect(credentials.generate('new', zero)).rejects.toThrow(/all-zero UID/);
    await expect(credentials.import('new', PSK, zero)).rejects.toThrow(/all-zero UID/);
    await expect(credentials.replace('desk', PSK, zero)).rejects.toThrow(/all-zero UID/);
    expect(await credentials.list()).toEqual([{ name: 'desk', uid: UID }]);
  });

  it('does not let a stale authenticated operation overwrite a newer revision', async () => {
    const store = new MemoryStore();
    const { credentials } = await importFixture(store);
    const operations = await Promise.allSettled([
      credentials.replace('desk', '11'.repeat(32)),
      credentials.replace('desk', '22'.repeat(32)),
    ]);
    expect(operations.filter((result) => result.status === 'fulfilled')).toHaveLength(1);
    const winner = operations[0]!.status === 'fulfilled' ? 0x11 : 0x22;
    const { psk } = await credentials.load('desk');
    try { expect(psk.every((byte) => byte === winner)).toBe(true); }
    finally { psk.fill(0); }
  });
});
