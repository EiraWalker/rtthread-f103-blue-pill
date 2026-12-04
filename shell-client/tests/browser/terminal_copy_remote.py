"""Verify real Chromium xterm copy and interrupt routing on fake BLE and Serial Shells."""

import argparse
from functools import partial
import hmac
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from terminal_copy import TOKEN, select_word


PSK = bytes(range(32))  # Public synthetic fixture, never a real board credential.
UID = bytes(range(16, 28))
NONCE = bytes(range(48, 64))
OUTPUT = f'\r\n{TOKEN}\r\nmsh >'.encode('ascii')
ETX = b'\x03'


def mac(key, message):
    return hmac.digest(key, message, 'sha256')


def packet(kind, body, tag_size=0):
    return bytes((0xb7, 1, kind)) + (len(body) + tag_size).to_bytes(2, 'big') + body


class BpmPeer:
    """Minimal independent BPM1 board: mutual proof, signed prompt and verified DATA."""

    def __init__(self):
        self.buffer = bytearray()
        self.state = 'hello'
        self.seq = 1

    def receive(self, chunk):
        self.buffer.extend(chunk)
        replies, received = [], []
        while len(self.buffer) >= 5:
            assert self.buffer[:2] == b'\xb7\x01', 'Invalid BPM1 framing from browser'
            size = 5 + int.from_bytes(self.buffer[3:5], 'big')
            if len(self.buffer) < size:
                break
            frame = bytes(self.buffer[:size])
            del self.buffer[:size]
            kind, body = frame[2], frame[5:]
            if self.state == 'hello':
                assert kind == 1 and len(body) == 16, 'Expected BPM1 HELLO'
                self.transcript = b'BPM1\x01' + UID + body + NONCE
                prk = mac(body + NONCE, PSK)
                self.c2s = mac(prk, self.transcript + b'c2s\x01')
                self.s2c = mac(prk, self.transcript + b's2c\x01')
                replies.append(packet(2, UID + NONCE + mac(PSK, b'server' + self.transcript)))
                self.state = 'proof'
            elif self.state == 'proof':
                assert kind == 3 and hmac.compare_digest(body, mac(PSK, b'client' + self.transcript)), 'Invalid client proof'
                replies.append(packet(4, mac(self.s2c, b'finished' + self.transcript)))
                prompt = packet(0x11, (1).to_bytes(8, 'big') + OUTPUT, tag_size=16)
                replies.append(prompt + mac(self.s2c, prompt)[:16])
                self.state = 'data'
            else:
                assert kind == 0x10 and 25 <= len(body) <= 88, 'Expected nonempty client DATA'
                assert int.from_bytes(body[:8], 'big') == self.seq, 'Unexpected client sequence'
                assert hmac.compare_digest(body[-16:], mac(self.c2s, frame[:-16])[:16]), 'Invalid client DATA tag'
                self.seq += 1
                received.extend(body[8:-16])
        return {'replies': [list(frame) for frame in replies], 'received': received}


DEVICE = r"""({ transport, output }) => {
  const fixture = window.remoteFixture = { bytes: [], error: null };
  function requireGesture() {
    if (!navigator.userActivation.isActive) throw new Error('Chooser lost user activation');
  }
  if (transport === 'ble') {
    const rx = Object.assign(new EventTarget(), { properties: { notify: true }, async startNotifications() {} });
    const tx = { properties: { write: true }, async writeValueWithResponse(chunk) {
      try {
        const { replies, received } = await window.fakeBpmWrite(Array.from(chunk));
        fixture.bytes.push(...received);
        for (const frame of replies) {
          for (let offset = 0; offset < frame.length; offset += 20) {
            rx.value = new DataView(Uint8Array.from(frame.slice(offset, offset + 20)).buffer);
            rx.dispatchEvent(new Event('characteristicvaluechanged'));
          }
        }
      } catch (error) {
        fixture.error = String(error);
        throw error;
      }
    }};
    const device = Object.assign(new EventTarget(), { name: 'Synthetic BPM1', id: 'fake', gatt: {
      async connect() { return this; }, disconnect() {},
      async getPrimaryService(uuid) {
        if (!uuid.startsWith('0000ffe0-')) throw new Error('Unexpected service');
        return { async getCharacteristic(uuid) {
          if (uuid.startsWith('0000ffe1-')) return tx;
          if (uuid.startsWith('0000ffe2-')) return rx;
          throw new Error('Unexpected characteristic');
        }};
      },
    }});
    Object.defineProperty(navigator, 'bluetooth', { value: {
      async requestDevice() { requireGesture(); return device; },
    }});
  } else {
    const port = Object.assign(new EventTarget(), {
      getInfo: () => ({ usbVendorId: 0x1209, usbProductId: 0x0001 }),
      async open() {
        this.readable = new ReadableStream({ start: reader => reader.enqueue(Uint8Array.from(output)) });
        this.writable = new WritableStream({ write: bytes => { fixture.bytes.push(...bytes); } });
      },
      async setSignals() {}, async close() {},
    });
    const serial = Object.assign(new EventTarget(), {
      async requestPort() { requireGesture(); return port; }, async getPorts() { return []; },
    });
    Object.defineProperty(navigator, 'serial', { value: serial });
  }
}"""


def connect(page, url, transport):
    if transport == 'ble':
        page.expose_function('fakeBpmWrite', BpmPeer().receive)
    page.add_init_script(f'({DEVICE})({json.dumps(dict(transport=transport, output=list(OUTPUT)))})')
    page.goto(url, timeout=15000)
    if transport == 'ble':
        page.get_by_role('textbox', name='Terminal input').focus()
        page.keyboard.type('key import-profile')
        page.keyboard.press('Enter')
        dialog = page.get_by_role('dialog', name='Key import-profile')
        dialog.get_by_label('Profile JSON').fill(json.dumps(dict(version=1, name='copy fixture', psk=PSK.hex(), uid=UID.hex())))
        dialog.get_by_role('button', name='Confirm').click()
        expect(page.locator('.xterm-rows').get_by_text('Key import-profile complete.', exact=True)).to_be_visible()
        page.get_by_role('button', name='Connect BLE', exact=True).click()
        heading, ready = 'Connect BLE', 'BLE · MSH'
    else:
        page.get_by_role('button', name='Connect Serial', exact=True).click()
        heading, ready = 'Serial settings', 'Serial · raw'
    page.get_by_role('dialog', name=heading).get_by_role('button', name='Choose device').click()
    expect(page.get_by_role('banner').get_by_role('status')).to_have_text(ready, timeout=8000)
    expect(page.locator('.xterm-rows').get_by_text(TOKEN, exact=True)).to_be_visible()


def verify(page, url, transport):
    connect(page, url, transport)
    input_box = page.get_by_role('textbox', name='Terminal input')
    selection = page.locator('.xterm-selection div').first
    word = page.locator('.xterm-rows').get_by_text(TOKEN, exact=True)
    expected = b''
    sentinel = 'clipboard unchanged'

    def check(label, marker, *, wire=b'', clipboard=sentinel):
        nonlocal expected
        # The marker goes through the same ordered route as the shortcut. Waiting
        # for it proves preceding writes have reached the fake wire without sleeps.
        expect(input_box).to_be_focused()
        page.keyboard.press(marker)
        page.wait_for_function('(byte) => remoteFixture.error || remoteFixture.bytes.includes(byte)', arg=ord(marker))
        trace = page.evaluate('remoteFixture')
        assert trace['error'] is None, trace['error']
        expected += wire + marker.encode('ascii')
        actual = bytes(trace['bytes'])
        assert actual == expected, f'{transport} {label}: expected wire {expected!r}, got {actual!r}'
        page.wait_for_function('(text) => navigator.clipboard.readText().then(value => value === text)', arg=clipboard, timeout=2000)

    for shortcut, marker in [('Control+c', 'a'), ('Control+Insert', 'b')]:
        page.evaluate('(text) => navigator.clipboard.writeText(text)', sentinel)
        select_word(page)
        page.keyboard.press(shortcut)
        check(f'{shortcut} with selection', marker, clipboard=TOKEN)

    select_word(page)
    page.keyboard.down('Control')
    page.keyboard.down('c')
    word.click(force=True)
    expect(selection).to_be_hidden()
    page.keyboard.down('c')  # Autorepeat must not turn a copy into an interrupt.
    page.keyboard.up('c')
    page.keyboard.up('Control')
    check('held Ctrl+C after selection clears', 'g', clipboard=TOKEN)

    for shortcut, marker, wire in [('Control+c', 'd', ETX), ('Control+Insert', 'e', b'')]:
        page.evaluate('(text) => navigator.clipboard.writeText(text)', sentinel)
        # xterm handles the pointer on its screen, not on the rendered text span.
        word.click(force=True)
        expect(selection).to_be_hidden()
        page.keyboard.press(shortcut)
        check(f'{shortcut} without selection', marker, wire=wire)

    select_word(page)
    page.get_by_role('button', name='Ctrl+C', exact=True).click()
    check('toolbar Ctrl+C with selection', 'f', wire=ETX)
    page.get_by_role('button', name='Return to local').click()
    expect(page.get_by_role('banner').get_by_role('status')).to_have_text('Local')


def verify_ble_error_text(page, url):
    page.expose_function('fakeBpmWrite', lambda _: {'replies': [[0x21]], 'received': []})
    page.add_init_script(f'({DEVICE})({json.dumps(dict(transport="ble", output=[]))})')
    page.goto(url, timeout=15000)
    page.get_by_role('textbox', name='Terminal input').focus()
    page.keyboard.type('key import-profile')
    page.keyboard.press('Enter')
    dialog = page.get_by_role('dialog', name='Key import-profile')
    dialog.get_by_label('Profile JSON').fill(json.dumps(dict(version=1, name='BLE error fixture', psk=PSK.hex())))
    dialog.get_by_role('button', name='Confirm').click()
    rows = page.locator('.xterm-rows')
    expect(rows).to_contain_text('Key import-profile complete.')
    page.get_by_role('button', name='Connect BLE').click()
    page.get_by_role('dialog', name='Connect BLE').get_by_role('button', name='Choose device').click()
    expect(rows).to_contain_text('Unexpected FFE2 record prefix')
    expect(page.get_by_role('banner').get_by_role('status')).to_have_text('Local')


def run(url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', args=['--mute-audio'])
        try:
            for transport in ('ble', 'serial'):
                context = browser.new_context(permissions=['clipboard-read', 'clipboard-write'], viewport={'width': 620, 'height': 780})
                try:
                    page = context.new_page()
                    page.set_default_timeout(5000)
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    verify(page, url, transport)
                    assert not errors, errors
                    print(f'PASS: {transport} selected/unselected Ctrl+C and Ctrl+Insert; toolbar Ctrl+C sends one ETX with selection.')
                finally:
                    context.close()
            verify_ble_error_text(browser.new_page(), url)
            print('PASS: malformed BLE handshake preserves the FFE2 terminal diagnostic.')
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', help='Use an already running local build instead of serving dist')
    args = parser.parse_args()
    if args.url:
        run(args.url)
        return
    dist = Path(__file__).resolve().parents[2] / 'dist'
    if not (dist / 'index.html').is_file():
        parser.error('Build the app with npm run build first')
    with ThreadingHTTPServer(('127.0.0.1', 0), partial(SimpleHTTPRequestHandler, directory=dist)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            run(f'http://127.0.0.1:{server.server_port}/')
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    main()
