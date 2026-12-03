"""Blue Pill BPM1 v1 BLE smoke test. Requires Python 3.10+ and bleak.
Select the target with --address (no discovery by device name).
No credentials are written to disk. Authentication provides no encryption.
"""
import argparse
import asyncio
import getpass
import hashlib
import hmac
import secrets
import struct


RX = '0000ffe1-0000-1000-8000-00805f9b34fb'
TX = '0000ffe2-0000-1000-8000-00805f9b34fb'
SERVICE = '0000ffe0-0000-1000-8000-00805f9b34fb'


def mac(key, data):
    return hmac.new(key, data, hashlib.sha256).digest()


def header(kind, n):
    return struct.pack('>BBBH', 0xB7, 1, kind, n)


def verify(p, kind, n):
    if p[:5] != header(kind, n) or len(p) != 5+n:
        raise ValueError(f'Unexpected handshake packet: {p[:5].hex()}')
    return p[5:]


async def run(args, key):
    from bleak import BleakClient
    from bluepill_ble_shell import Records, print_discovered_device, scan_for_address

    dev = await scan_for_address(args.address)
    print_discovered_device(dev)
    records = Records(telemetry=True)
    async with BleakClient(dev, timeout=20.0) as client:
        service = client.services.get_service(SERVICE)
        if service is None:
            raise RuntimeError('FFE0 service missing')
        rx = service.get_characteristic(RX)
        tx = service.get_characteristic(TX)
        if rx is None or tx is None:
            raise RuntimeError('FFE1/FFE2 characteristics missing')
        response = 'write' in rx.properties
        if not response and 'write-without-response' not in rx.properties:
            raise RuntimeError('FFE1 is not writable')
        await client.start_notify(tx, records.notify)

        async def send(p):
            for i in range(0, len(p), 20):
                await client.write_gatt_char(rx, p[i:i+20], response=response)
                if not response:
                    await asyncio.sleep(0.02)

        nc = secrets.token_bytes(16)
        await send(header(1,16) + nc)
        body = verify(await records.get(3.0), 2, 60)
        uid, ns, rs = body[:12], body[12:28], body[28:]
        transcript = b'BPM1\x01' + uid + nc + ns
        if args.uid and uid.hex() != args.uid.lower():
            raise RuntimeError('Board UID does not match expected UID')
        if not hmac.compare_digest(rs, mac(key, b'server' + transcript)):
            raise RuntimeError('Server HMAC mismatch: wrong PSK or unexpected peer')
        print('CHALLENGE verified; board UID:', uid.hex())
        prk = mac(nc+ns, key)
        c2s = mac(prk, transcript+b'c2s\x01')
        s2c = mac(prk, transcript+b's2c\x01')
        await send(header(3,32) + mac(key, b'client'+transcript))
        finish = verify(await records.get(3.0), 4, 32)
        if not hmac.compare_digest(finish, mac(s2c, b'finished'+transcript)):
            raise RuntimeError('DONE HMAC mismatch')
        print('Authentication OK')
        seq_in = 1

        def decode(p):
            nonlocal seq_in
            if len(p) < 30 or len(p) > 93 or p[2] != 0x11:
                raise RuntimeError('Invalid server DATA packet')
            if not hmac.compare_digest(p[-16:], mac(s2c, p[:-16])[:16]):
                raise RuntimeError('Server DATA HMAC mismatch')
            if int.from_bytes(p[5:13], 'big') != seq_in:
                raise RuntimeError('Unexpected server sequence')
            seq_in += 1
            return p[13:-16]

        async def read_prompt():
            out = bytearray()
            deadline = asyncio.get_running_loop().time()+8
            while True:
                remaining = deadline-asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError('Timed out waiting for MSH prompt')
                payload = decode(await records.get(remaining))
                out.extend(payload)
                print(payload.decode('utf-8', errors='replace'), end='', flush=True)
                if b'msh >' in out or b'msh>' in out:
                    print()
                    return

        await read_prompt()
        payload = args.command.encode('ascii') + b'\r'
        for idx, offset in enumerate(range(0,len(payload),64),1):
            chunk = payload[offset:offset+64]
            p = header(0x10, 8+len(chunk)+16) + idx.to_bytes(8,'big') + chunk
            await send(p+mac(c2s,p)[:16])
        await read_prompt()
        print('MSH smoke test completed; disconnecting BLE.')
        await client.stop_notify(tx)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--address', required=True, help='BLE address of the expected device')
    parser.add_argument('--uid', help='Expected 24-character board UID (recommended after commissioning)')
    parser.add_argument('--command', default='version', help='One MSH command, default: version')
    args = parser.parse_args()
    if not args.address.strip():
        parser.error('--address must not be empty')
    secret = getpass.getpass('PSK (64 hex digits): ')
    if len(secret) != 64 or any(c not in '0123456789abcdefABCDEF' for c in secret):
        parser.error('PSK must contain exactly 64 hex digits')
    try:
        asyncio.run(run(args, bytes.fromhex(secret)))
    except (Exception, KeyboardInterrupt) as exc:
        print(f'FAILED: {type(exc).__name__}: {exc}')
        raise SystemExit(1)


if __name__ == '__main__':
    main()
