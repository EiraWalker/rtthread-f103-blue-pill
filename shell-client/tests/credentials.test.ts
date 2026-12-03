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
const PASSWORD = 'test password';
const UID = '00112233445566778899aabb';

async function importFixture(store = new MemoryStore()) {
  const credentials = new Credentials(store);
  await credentials.import('desk', PSK, PASSWORD, UID);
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

// Each case uses the production KDF; leave headroom for shared CI runners.
describe('named credentials', { timeout: 20_000 }, () => {
  it('persists an encrypted import and unlocks it from a fresh instance', async () => {
    const { store } = await importFixture();
    const record = store.records.get('desk')!;
    expect(record).toMatchObject({ name: 'desk', uid: UID, version: 1, iterations: 600_000 });
    expect(record.salt).toHaveLength(16);
    expect(record.iv).toHaveLength(12);
    expect(record.ciphertext).toHaveLength(48);
    const serialized = JSON.stringify(record);
    expect(serialized.includes(PASSWORD) || serialized.includes(PSK)).toBe(false);
    const credentials = new Credentials(store);
    expect(await credentials.list()).toEqual([{ name: 'desk', uid: UID }]);
    const { psk, uid } = await credentials.unlock('desk', PASSWORD);
    const matches = uid === UID;
    expectFixturePsk(psk);
    expect(matches).toBe(true);
  });

  it('generates independent 32-byte keys and leaves a duplicate name intact', async () => {
    const store = new MemoryStore();
    const credentials = new Credentials(store);
    await credentials.generate('one', PASSWORD);
    await credentials.generate('two', PASSWORD);
    await expect(credentials.import('one', PSK, PASSWORD)).rejects.toThrow('already exists');
    await expect(credentials.generate('two', PASSWORD)).rejects.toThrow('already exists');
    expect(await credentials.list()).toEqual([{ name: 'one' }, { name: 'two' }]);
    const one = await credentials.unlock('one', PASSWORD);
    try {
      const two = await credentials.unlock('two', PASSWORD);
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

  it('requires the current password for all mutations and rotates the encryption', async () => {
    const { credentials, store } = await importFixture();
    const initial = store.records.get('desk')!;
    const wrong = 'wrong password';
    const next = 'new test password';
    await expect(credentials.unlock('desk', wrong)).rejects.toThrow('Wrong password or damaged credential');
    await expect(credentials.replace('desk', PSK, wrong)).rejects.toThrow('Wrong password or damaged credential');
    await expect(credentials.changePassword('desk', wrong, next)).rejects.toThrow('Wrong password or damaged credential');
    await expect(credentials.delete('desk', wrong)).rejects.toThrow('Wrong password or damaged credential');
    expect(store.records.get('desk')).toBe(initial);

    await credentials.changePassword('desk', PASSWORD, next);
    const rotated = store.records.get('desk')!;
    expect(rotated.salt).not.toEqual(initial.salt);
    expect(rotated.iv).not.toEqual(initial.iv);
    expect(rotated.ciphertext).not.toEqual(initial.ciphertext);
    await expect(credentials.unlock('desk', PASSWORD)).rejects.toThrow('Wrong password or damaged credential');
    const { psk, uid } = await credentials.unlock('desk', next);
    expectFixturePsk(psk);
    expect(uid).toBe(UID);
    await credentials.delete('desk', next);
    expect(await credentials.list()).toEqual([]);
    await expect(credentials.unlock('desk', next)).rejects.toThrow('not found');
  });

  it('replaces the PSK without clearing a UID, and accepts an explicit new UID', async () => {
    const { credentials, store } = await importFixture();
    const initial = store.records.get('desk')!;
    await credentials.replace('desk', '4F'.repeat(32), PASSWORD);
    const replaced = store.records.get('desk')!;
    expect(replaced.salt).not.toEqual(initial.salt);
    expect(replaced.iv).not.toEqual(initial.iv);
    const { psk, uid } = await credentials.unlock('desk', PASSWORD);
    try {
      expect(psk.every((byte) => byte === 0x4f)).toBe(true);
      expect(uid).toBe(UID);
    } finally {
      psk.fill(0);
    }
    const newUid = 'FF112233445566778899AABB';
    await credentials.replace('desk', PSK, PASSWORD, newUid);
    const updated = await credentials.unlock('desk', PASSWORD);
    expectFixturePsk(updated.psk);
    expect(updated.uid).toBe(newUid.toLowerCase());
    await expect(credentials.replace('missing', PSK, PASSWORD)).rejects.toThrow('not found');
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
      await expect(credentials.unlock(edited.name, PASSWORD)).rejects.toThrow('Wrong password or damaged credential');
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
      const unlocked = await credentials.unlock('desk', PASSWORD);
      expectFixturePsk(unlocked.psk);
      expect(unlocked.uid).toBe(UID);
    } finally {
      decrypt.mockRestore();
    }
  });

  it('rejects unsupported versions, unsafe KDF settings, and malformed lengths before deriving a key', async () => {
    const { credentials, store } = await importFixture();
    const original = store.records.get('desk')!;
    for (const edited of [
      { ...original, version: 2 },
      { ...original, kdf: 'PBKDF2-SHA1' },
      { ...original, cipher: 'AES-128-GCM' },
      { ...original, iterations: 599_999 },
      { ...original, iterations: 1_200_001 },
      { ...original, iterations: 600_000.5 },
      { ...original, salt: new Uint8Array(15) },
      { ...original, iv: new Uint8Array(11) },
      { ...original, ciphertext: new Uint8Array(47) },
    ]) {
      // The persistence boundary is untrusted; simulate corrupted storage values.
      store.records.set('desk', edited as CredentialRecord);
      await expect(credentials.unlock('desk', PASSWORD)).rejects.toThrow('Invalid or unsupported credential format');
      expect(await credentials.list()).toEqual([]);
    }
  });

  it('rejects malformed inputs without creating a record', async () => {
    const credentials = new Credentials(new MemoryStore());
    await expect(credentials.import('desk', `${PSK}\n`, PASSWORD)).rejects.toThrow('64 hexadecimal characters');
    await expect(credentials.import('desk', PSK, PASSWORD, `${UID}\n`)).rejects.toThrow('24 hexadecimal characters');
    await expect(credentials.generate('desk', '')).rejects.toThrow('Invalid unlock password');
    await expect(credentials.generate('desk\u001b[2J', PASSWORD)).rejects.toThrow('Invalid credential name');
    expect(await credentials.list()).toEqual([]);
  });

  it('rejects all-zero UID bindings without changing existing credentials', async () => {
    const { credentials } = await importFixture();
    const zero = '0'.repeat(24);
    await expect(credentials.generate('new', PASSWORD, zero)).rejects.toThrow(/all-zero UID/);
    await expect(credentials.import('new', PSK, PASSWORD, zero)).rejects.toThrow(/all-zero UID/);
    await expect(credentials.replace('desk', PSK, PASSWORD, zero)).rejects.toThrow(/all-zero UID/);
    expect(await credentials.list()).toEqual([{ name: 'desk', uid: UID }]);
  });

  it('does not let a stale authenticated operation overwrite a newer revision', async () => {
    const store = new MemoryStore();
    const { credentials } = await importFixture(store);
    const operations = await Promise.allSettled([
      credentials.changePassword('desk', PASSWORD, 'new password one'),
      credentials.changePassword('desk', PASSWORD, 'new password two'),
    ]);
    expect(operations.filter((result) => result.status === 'fulfilled')).toHaveLength(1);
    const winnerPassword = operations[0]!.status === 'fulfilled' ? 'new password one' : 'new password two';
    expectFixturePsk((await credentials.unlock('desk', winnerPassword)).psk);
  });
});
