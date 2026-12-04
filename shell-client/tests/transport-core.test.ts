import { describe, expect, it, vi } from 'vitest';
import { ByteTransport } from '../src/transport/transport';

const bytes = (...values: number[]) => Uint8Array.of(...values);
const deferred = () => {
  let resolve!: () => void;
  const promise = new Promise<void>((done) => { resolve = done; });
  return { promise, resolve };
};

describe('byte transport lifetime', () => {
  it('copies and drains early bytes in order', () => {
    const link = new ByteTransport('serial', 'Port', 'test', async () => {}, async () => {});
    const first = bytes(0, 255);
    link.receive(first);
    first.fill(42);
    const receive = vi.fn();
    link.receive(bytes(1));
    link.setReceiver(receive);
    expect(receive.mock.calls).toEqual([[bytes(0, 255)], [bytes(1)]]);
  });

  it('reports an early terminal error once and drops old data', async () => {
    const release = vi.fn(async () => {});
    const link = new ByteTransport('serial', 'Port', 'test', async () => {}, release);
    const reason = new Error('unplugged');
    link.receive(bytes(1));
    link.fail(reason);
    link.fail(new Error('late error'));
    link.receive(bytes(2));
    const receive = vi.fn();
    const lost = vi.fn();
    link.setReceiver(receive);
    link.setDisconnectHandler(lost);
    link.setDisconnectHandler(lost);
    expect(receive).not.toHaveBeenCalled();
    expect(lost).toHaveBeenCalledExactlyOnceWith(reason);
    await expect(link.write(bytes(1))).rejects.toBe(reason);
    await Promise.all([link.close(), link.close()]);
    expect(release).toHaveBeenCalledTimes(1);
  });

  it('serializes writes and does not start queued writes after closing', async () => {
    const gate = deferred();
    const writes = vi.fn(() => gate.promise);
    const link = new ByteTransport('serial', 'Port', 'test', writes, async () => {});
    const first = link.write(bytes(1));
    const second = link.write(bytes(2));
    const rejection = Promise.allSettled([first, second]);
    await Promise.resolve();
    expect(writes.mock.calls).toEqual([[bytes(1)]]);
    await link.close();
    expect((await rejection).map(({ status }) => status)).toEqual(['rejected', 'rejected']);
    gate.resolve();
    expect(writes).toHaveBeenCalledTimes(1);
  });

  it('bounds queued bytes and makes saturation a terminal failure', async () => {
    const link = new ByteTransport('serial', 'Port', 'test', async () => {}, async () => {});
    const lost = vi.fn();
    link.setDisconnectHandler(lost);
    await expect(link.write(new Uint8Array(1024 * 1024))).rejects.toThrow(/queue limit/i);
    expect(lost).toHaveBeenCalledTimes(1);
    await link.close();
  });

  it('wipes a sensitive write copy only when the backend stops using it', async () => {
    const gate = deferred();
    let received: Uint8Array | undefined;
    const link = new ByteTransport('serial', 'Port', 'test', (data) => { received = data; return gate.promise; }, async () => {});
    const key = bytes(32, 64);
    const write = link.write(key, true);
    const rejected = expect(write).rejects.toThrow('Transport closed');
    await link.close();
    await rejected;
    expect(received).toEqual(bytes(32, 64));
    gate.resolve();
    await vi.waitFor(() => expect(received).toEqual(bytes(0, 0)));
    expect(key).toEqual(bytes(32, 64));
  });

  it('times out a hung write and rejects queued work without starting it', async () => {
    vi.useFakeTimers();
    try {
      const gate = deferred();
      const writes = vi.fn(() => gate.promise);
      const link = new ByteTransport('ble', 'BLE', 'test', writes, async () => {});
      const result = Promise.allSettled([link.write(bytes(1)), link.write(bytes(2))]);
      await vi.advanceTimersByTimeAsync(20_000);
      const [first, second] = await result;
      expect(first).toMatchObject({ status: 'rejected', reason: { message: expect.stringMatching(/timed out/i) } });
      expect(second).toEqual(first);
      expect(writes).toHaveBeenCalledTimes(1);
      gate.resolve();
    } finally { vi.useRealTimers(); }
  });
});
