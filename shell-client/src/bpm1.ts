const MAGIC = 0xb7;
const VERSION = 1;
const HEADER_SIZE = 5;
const UID_SIZE = 12;
const NONCE_SIZE = 16;
const PROOF_SIZE = 32;
const CHALLENGE_PROOF_OFFSET = HEADER_SIZE + UID_SIZE + NONCE_SIZE;
const SEQ_SIZE = 8;
const TAG_SIZE = 16;
export const MAX_PAYLOAD = 64;
const DATA_OVERHEAD = SEQ_SIZE + TAG_SIZE;
const MAX_PACKET = HEADER_SIZE + DATA_OVERHEAD + MAX_PAYLOAD;
const MAX_TELEMETRY = 1024; // Includes the LF, as in the Python client.
const TELEMETRY_PREFIX = [0x40, 0x41, 0x49, 0x52, 0x20]; // @AIR + space

export const Packet = {
  hello: 0x01,
  challenge: 0x02,
  proof: 0x03,
  done: 0x04,
  c2s: 0x10,
  s2c: 0x11,
} as const;

function packetSize(header: Uint8Array): number {
  if (header[0] !== MAGIC || header[1] !== VERSION) throw new Error('Invalid BPM1 header');
  const type = header[2];
  const size = header[3]! * 256 + header[4]!;
  switch (type) {
    case Packet.hello: if (size === NONCE_SIZE) return HEADER_SIZE + size; break;
    case Packet.challenge: if (size === UID_SIZE + NONCE_SIZE + PROOF_SIZE) return HEADER_SIZE + size; break;
    case Packet.proof:
    case Packet.done: if (size === PROOF_SIZE) return HEADER_SIZE + size; break;
    case Packet.c2s:
    case Packet.s2c:
      if (size > DATA_OVERHEAD && size <= DATA_OVERHEAD + MAX_PAYLOAD) return HEADER_SIZE + size;
      break;
    default: throw new Error('Unknown BPM1 packet type');
  }
  throw new Error('Invalid BPM1 packet length');
}

/** BPM1 uses one ordered byte stream. Discard telemetry only at record boundaries. */
export class BpmRecordParser {
  private readonly buffer = new Uint8Array(MAX_PACKET);
  private length = 0;
  private target = HEADER_SIZE;
  private telemetry = false;
  private record = 0;

  // Changes for each new partial record even if the previous record ended in the same push.
  get pendingRecordId(): number | undefined { return this.length ? this.record : undefined; }

  push(bytes: Uint8Array, onPacket: (packet: Uint8Array<ArrayBuffer>) => void): void {
    for (const byte of bytes) {
      if (this.length === 0) {
        this.record++;
        this.telemetry = byte === TELEMETRY_PREFIX[0];
        if (!this.telemetry && byte !== MAGIC) throw new Error('Unexpected BPM1 stream record prefix');
      }
      if (this.telemetry) {
        if (this.length < TELEMETRY_PREFIX.length && byte !== TELEMETRY_PREFIX[this.length]) {
          throw new Error('Invalid BPM1 stream telemetry prefix');
        }
        this.length++;
        if (byte === 0x0a) this.length = 0;
        else if (this.length >= MAX_TELEMETRY) throw new Error('Overlong BPM1 stream telemetry');
        continue;
      }
      this.buffer[this.length++] = byte;
      if (this.length === HEADER_SIZE) this.target = packetSize(this.buffer);
      if (this.length === this.target) {
        const packet = this.buffer.slice(0, this.length);
        this.length = 0;
        this.target = HEADER_SIZE;
        onPacket(packet);
      }
    }
  }

  clear(): void {
    this.length = 0;
    this.target = HEADER_SIZE;
    this.telemetry = false;
    this.buffer.fill(0);
  }
}

const ascii = (value: string) => new TextEncoder().encode(value);
const TRANSCRIPT_PREFIX = ascii('BPM1\x01');
const SERVER_LABEL = ascii('server');
const CLIENT_LABEL = ascii('client');
const FINISHED_LABEL = ascii('finished');
const HMAC = { name: 'HMAC', hash: 'SHA-256' };
const MAX_SEQUENCE = 0xffff_ffff_ffff_ffffn;

function join(...parts: Uint8Array[]): Uint8Array<ArrayBuffer> {
  const out = new Uint8Array(parts.reduce((size, part) => size + part.length, 0));
  let offset = 0;
  for (const part of parts) {
    out.set(part, offset);
    offset += part.length;
  }
  return out;
}

function makePacket(type: number, bodyLength: number): Uint8Array<ArrayBuffer> {
  const packet = new Uint8Array(HEADER_SIZE + bodyLength);
  packet.set([MAGIC, VERSION, type, bodyLength >>> 8, bodyLength & 0xff]);
  return packet;
}

function requirePacket(packet: Uint8Array, type: number): void {
  if (packet.length < HEADER_SIZE || packetSize(packet) !== packet.length || packet[2] !== type) {
    throw new Error('Unexpected BPM1 packet');
  }
}

function checkSequence(seq: bigint): void {
  if (seq < 1n || seq > MAX_SEQUENCE) throw new Error('BPM1 sequence exhausted or invalid');
}

export function createHello(nc: Uint8Array): Uint8Array<ArrayBuffer> {
  if (nc.length !== NONCE_SIZE) throw new Error('Invalid BPM1 client nonce');
  const packet = makePacket(Packet.hello, nc.length);
  packet.set(nc, HEADER_SIZE);
  return packet;
}

export interface BpmPsk {
  readonly hmac: CryptoKey;
  readonly hkdf: CryptoKey;
}

export async function importBpmPsk(psk: Uint8Array): Promise<BpmPsk> {
  if (psk.length !== 32) throw new Error('BPM1 PSK must contain 32 bytes');
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) throw new Error('BPM1 requires Web Crypto in a secure context');
  const raw = new Uint8Array(psk);
  try {
    // Web Crypto copies BufferSource inputs at invocation; keep only non-extractable keys.
    return Promise.all([
      subtle.importKey('raw', raw, HMAC, false, ['sign', 'verify']),
      subtle.importKey('raw', raw, 'HKDF', false, ['deriveKey']),
    ]).then(([hmac, hkdf]) => ({ hmac, hkdf }));
  } finally {
    raw.fill(0);
  }
}

export interface ChallengeReply {
  readonly uid: string;
  readonly proof: Uint8Array<ArrayBuffer>;
  readonly transcript: Uint8Array<ArrayBuffer>;
  readonly c2s: CryptoKey;
  readonly s2c: CryptoKey;
}

export async function answerChallenge(
  psk: BpmPsk,
  nc: Uint8Array,
  packet: Uint8Array<ArrayBuffer>,
  expectedUid?: string,
): Promise<ChallengeReply> {
  if (nc.length !== NONCE_SIZE) throw new Error('Invalid BPM1 client nonce');
  requirePacket(packet, Packet.challenge);
  const uidBytes = packet.subarray(HEADER_SIZE, HEADER_SIZE + UID_SIZE);
  const ns = packet.subarray(HEADER_SIZE + UID_SIZE, CHALLENGE_PROOF_OFFSET);
  const transcript = join(TRANSCRIPT_PREFIX, uidBytes, nc, ns);
  const salt = join(nc, ns);
  const subtle = globalThis.crypto.subtle;
  if (!await subtle.verify(HMAC, psk.hmac, packet.subarray(CHALLENGE_PROOF_OFFSET), join(SERVER_LABEL, transcript))) {
    throw new Error('BPM1 server proof mismatch (wrong PSK or unexpected peer)');
  }
  const uid = Array.from(uidBytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
  if (expectedUid !== undefined && uid !== expectedUid.toLowerCase()) {
    throw new Error('Authenticated board UID does not match the expected UID');
  }
  const derive = (direction: 'c2s' | 's2c', usages: KeyUsage[]) => subtle.deriveKey({
    name: 'HKDF', hash: 'SHA-256', salt, info: join(transcript, ascii(direction)),
  }, psk.hkdf, { ...HMAC, length: 256 }, false, usages);
  const [tag, c2s, s2c] = await Promise.all([
    subtle.sign(HMAC, psk.hmac, join(CLIENT_LABEL, transcript)),
    derive('c2s', ['sign']),
    derive('s2c', ['sign', 'verify']),
  ]);
  const proof = makePacket(Packet.proof, PROOF_SIZE);
  proof.set(new Uint8Array(tag), HEADER_SIZE);
  return { uid, proof, transcript, c2s, s2c };
}

export async function verifyDone(
  reply: Pick<ChallengeReply, 's2c' | 'transcript'>,
  packet: Uint8Array<ArrayBuffer>,
): Promise<void> {
  requirePacket(packet, Packet.done);
  if (!await globalThis.crypto.subtle.verify(HMAC, reply.s2c, packet.subarray(HEADER_SIZE),
    join(FINISHED_LABEL, reply.transcript))) {
    throw new Error('BPM1 DONE proof mismatch');
  }
}

export async function encodeData(key: CryptoKey, seq: bigint, payload: Uint8Array): Promise<Uint8Array<ArrayBuffer>> {
  checkSequence(seq);
  if (!payload.length || payload.length > MAX_PAYLOAD) throw new Error('Invalid BPM1 DATA payload length');
  const packet = makePacket(Packet.c2s, DATA_OVERHEAD + payload.length);
  new DataView(packet.buffer).setBigUint64(HEADER_SIZE, seq);
  packet.set(payload, HEADER_SIZE + SEQ_SIZE);
  const end = packet.length - TAG_SIZE;
  const tag = new Uint8Array(await globalThis.crypto.subtle.sign(HMAC, key, packet.subarray(0, end)));
  packet.set(tag.subarray(0, TAG_SIZE), end);
  tag.fill(0);
  return packet;
}

export async function decodeData(
  key: CryptoKey,
  expectedSeq: bigint,
  packet: Uint8Array<ArrayBuffer>,
): Promise<Uint8Array<ArrayBuffer>> {
  requirePacket(packet, Packet.s2c);
  checkSequence(expectedSeq);
  if (new DataView(packet.buffer, packet.byteOffset, packet.byteLength).getBigUint64(HEADER_SIZE) !== expectedSeq) {
    throw new Error('Unexpected BPM1 server sequence');
  }
  const end = packet.length - TAG_SIZE;
  // Web Crypto HMAC verify expects the entire 32-byte digest. For BPM1's truncated
  // tag, compare all 16 bytes without a data-dependent early exit (JS is not constant-time guaranteed).
  const tag = new Uint8Array(await globalThis.crypto.subtle.sign(HMAC, key, packet.subarray(0, end)));
  let diff = 0;
  for (let i = 0; i < TAG_SIZE; i++) diff |= tag[i]! ^ packet[end + i]!;
  tag.fill(0);
  if (diff !== 0) throw new Error('BPM1 server DATA tag mismatch');
  return packet.slice(HEADER_SIZE + SEQ_SIZE, end);
}
