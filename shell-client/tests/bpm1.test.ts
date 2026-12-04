import { describe, expect, it } from 'vitest';
import {
  BpmRecordParser, createHello, importBpmPsk, answerChallenge, verifyDone, encodeData, decodeData,
} from '../src/bpm1';

const bytes = (hex: string) => Uint8Array.from(hex.match(/../g)!, (pair) => Number.parseInt(pair, 16));
const text = (value: string) => new TextEncoder().encode(value);
const join = (...parts: Uint8Array[]) => Uint8Array.from(parts.flatMap((part) => [...part]));

// Fixtures from tests/ble-auth/protocol_vectors.py (synthetic PSK).
const hello = bytes('b701010010202122232425262728292a2b2c2d2e2f');
const s2c2 = bytes('b70111001900000000000000025935e146a555b445bc721faf75734cfd66');

const key = Uint8Array.from({ length: 32 }, (_, i) => i);
const challenge = bytes('b70102003c101112131415161718191a1b303132333435363738393a3b3c3d3e3f4ac63301db4d55a14b6d30d54c3caa0766beec9a898e6a0f9ab4eb5bf1cc3dec');
const proof = bytes('b701030020f06128464cb213764acd45c9e6a7ca9cb52cae54d349487ec29d0583f74fe208');
const done = bytes('b7010400207599c0e172e26efa729bb0b78ed71e25362afc188e067c5622d590b0d9455311');
const c2s1 = bytes('b701100019000000000000000158750a0854637fe9eed36a8b11cbd49bd6');
const s2cFinal = bytes('b701110019ffffffffffffffff59cfa07a2c71f8b39bafd076b5c81bfe0a');

const uid = '101112131415161718191a1b';
const nc = hello.slice(5);
const answer = async (psk = key, expected?: string) => answerChallenge(await importBpmPsk(psk), nc, challenge, expected);

it('matches the independent Python handshake and both DATA directions', async () => {
  expect(createHello(nc)).toEqual(hello);
  const reply = await answer(key, uid.toUpperCase());
  expect(reply.uid).toBe(uid);
  expect(reply.proof).toEqual(proof);
  await expect(verifyDone(reply, done)).resolves.toBeUndefined();
  await expect(encodeData(reply.c2s, 1n, text('X'))).resolves.toEqual(c2s1);
  await expect(decodeData(reply.s2c, 2n, s2c2)).resolves.toEqual(text('Y'));
  await expect(decodeData(reply.s2c, 0xffff_ffff_ffff_ffffn, s2cFinal)).resolves.toEqual(text('Y'));
  await expect(encodeData(reply.c2s, 0x1_0000_0000_0000_0000n, text('X'))).rejects.toThrow(/sequence/i);
});

it('rejects independently corrupted proofs, mismatched UID, sequence, direction, and DATA tags', async () => {
  const flipLast = (input: Uint8Array) => {
    const result = input.slice();
    result[result.length - 1] = result[result.length - 1]! ^ 1;
    return result;
  };
  await expect(answer(flipLast(key), '000000000000000000000000')).rejects.toThrow(/proof mismatch/i);
  await expect(answer(key, '000000000000000000000000')).rejects.toThrow(/uid/i);
  const reply = await answer();
  await expect(verifyDone(reply, flipLast(done))).rejects.toThrow(/DONE proof/i);
  await expect(decodeData(reply.s2c, 3n, s2c2)).rejects.toThrow(/sequence/i);
  await expect(decodeData(reply.s2c, 1n, c2s1)).rejects.toThrow(/packet/i);
  await expect(decodeData(reply.s2c, 2n, flipLast(s2c2))).rejects.toThrow(/tag/i);
});

describe('BPM1 records', () => {
  it('does not scan inside binary records for telemetry markers', () => {
    const frame = join(bytes('b7011100200000000000000001'), text('@AIR x\n!'), new Uint8Array(16));
    const parser = new BpmRecordParser();
    const frames: Uint8Array[] = [];
    const onFrame = (item: Uint8Array) => frames.push(item);
    for (const byte of join(text('@AIR discarded\n'), frame, hello)) parser.push(Uint8Array.of(byte), onFrame);
    expect(frames).toEqual([frame, hello]);
  });

  it('bounds complete and incomplete telemetry records', () => {
    const parser = new BpmRecordParser();
    const receive = () => { throw new Error('Not a BPM1 record'); };
    expect(() => parser.push(text('@AIR ' + 'x'.repeat(1018) + '\n'), receive)).not.toThrow();
    expect(() => parser.push(text('@AIR ' + 'x'.repeat(1019) + '\n'), receive)).toThrow(/overlong/i);
    parser.clear();
    expect(() => parser.push(text('@AIR ' + 'x'.repeat(1019)), receive)).toThrow(/overlong/i);
    parser.clear();
    expect(() => parser.push(text('@AI! masquerade\n'), receive)).toThrow(/prefix/i);
  });

  it.each([
    ['unsupported version', 'b702110019', /header/i],
    ['empty DATA', 'b701110018', /length/i],
    ['oversized DATA', 'b701110059', /length/i],
    ['wrong CHALLENGE length', 'b70102003b', /length/i],
    ['unknown type', 'b701120019', /type/i],
  ])('rejects %s before buffering its body', (_name, header, error) => {
    expect(() => new BpmRecordParser().push(bytes(header), () => {})).toThrow(error);
  });
  it('reassembles every split of coalesced BPM1 and telemetry records', () => {
    const input = join(text('@AIR sample\r\n'), hello, text('@AIR discarded\n'), s2c2);
    for (let split = 0; split <= input.length; split++) {
      const frames: Uint8Array[] = [];
      const parser = new BpmRecordParser();
      const receive = (packet: Uint8Array) => frames.push(packet);
      parser.push(input.subarray(0, split), receive);
      parser.push(input.subarray(split), receive);
      expect(frames).toEqual([hello, s2c2]);
      expect(parser.pendingRecordId).toBeUndefined();
    }
  });
});
