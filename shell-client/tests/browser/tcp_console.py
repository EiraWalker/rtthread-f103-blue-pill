"""Exercise Connect TCP in Chromium with a mocked Android socket bridge."""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright
from terminal_copy_remote import BpmPeer, PSK, UID, TOKEN


BRIDGE = r'''(() => {
  const fixture = window.tcpFixture = {calls: [], inputs: [], releasePrompt() { enqueue(prompt.splice(0)); }};
  const methods = ['open', 'write', 'read', 'close'];
  const plugin = 'BpmTcpSocket';
  const chunks = [], prompt = [];
  let reader, active;
  const encode = bytes => btoa(String.fromCharCode(...bytes));
  const ascii = text => Array.from(new TextEncoder().encode(text));
  function enqueue(bytes) {
    if (!bytes.length) return;
    if (reader) { const send = reader; reader = undefined; send({data: encode(bytes)}); }
    else chunks.push(bytes);
  }
  window.androidBridge = {};
  window.Capacitor = {
    PluginHeaders: [
      {name: plugin, methods: methods.map(name => ({name, rtype: 'promise'}))},
      {name: 'BluetoothLe', methods: [{name: 'requestDevice', rtype: 'promise'}]},
    ],
    async nativePromise(name, method, options) {
      fixture.calls.push({name, method, id: options.id});
      if (name !== plugin || !methods.includes(method)) throw new Error('Unexpected native call');
      const {id} = options;
      if (method === 'open') {
        if (active || Object.keys(options).sort().join(',') !== 'host,id,port' ||
            options.host !== 'bridge.example.ts.net' || options.port !== 2324) throw new Error('Unexpected endpoint');
        active = id;
        await window.fixtureOpen(id);
        return;
      }
      if (active !== id) throw new Error('Stale connection');
      if (method === 'close') {
        const send = reader;
        reader = undefined; active = undefined; chunks.length = 0; prompt.length = 0;
        send?.({data: null});
        return;
      }
      if (method === 'read') {
        if (chunks.length) return {data: encode(chunks.shift())};
        if (reader) throw new Error('Multiple outstanding reads');
        return new Promise(resolve => { reader = resolve; });
      }
      const bytes = Array.from(atob(options.data), c => c.charCodeAt(0));
      const {replies, received} = await window.fixtureWrite(id, bytes);
      fixture.inputs.push(...received);
      if (replies.length === 1) {
        enqueue(ascii('@A'));
        enqueue([...ascii('IR synthetic\n'), ...replies[0].slice(0, 3)]);
        enqueue(replies[0].slice(3));
      } else if (replies.length === 2) {
        // Even a prompt-looking token in plaintext telemetry cannot enable MSH.
        enqueue([...replies[0], ...ascii('@AIR msh > hidden\n')]);
        prompt.push(...replies[1]);
      }
    },
  };
})();'''


def run(url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome')
        try:
            web = browser.new_page()
            web.goto(url)
            expect(web.get_by_role('button', name='Connect TCP')).to_be_disabled()
            web.get_by_role('textbox', name='Terminal input').focus()
            web.keyboard.type('connect tcp')
            web.keyboard.press('Enter')
            expect(web.locator('.xterm-rows')).to_contain_text('Raw TCP is only available in the Android app.')
            web.close()

            page = browser.new_page()
            errors, peers, hello = [], {}, []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.add_init_script(BRIDGE)

            def opened(connection):
                assert connection not in peers
                peers[connection] = BpmPeer()

            def receive(connection, data):
                wire = bytes(data)
                assert PSK not in wire
                if wire[:3] == b'\xb7\x01\x01':
                    hello.append(wire[5:])
                return peers[connection].receive(wire)

            page.expose_function('fixtureOpen', opened)
            page.expose_function('fixtureWrite', receive)
            page.goto(url)
            entry = page.get_by_role('textbox', name='Terminal input')
            rows = page.locator('.xterm-rows')
            status = page.get_by_role('banner').get_by_role('status')
            entry.focus()
            page.keyboard.type('key import-profile')
            page.keyboard.press('Enter')
            profile = page.get_by_role('dialog', name='Key import-profile')
            profile.get_by_label('Profile JSON').fill(json.dumps(dict(version=1, name='Fixture', psk=PSK.hex(),
                uid=UID.hex(), manufacturerData=dict(companyIdentifier=4660, dataPrefix='baad'))))
            profile.get_by_role('button', name='Confirm').click()
            expect(rows).to_contain_text('Key import-profile complete.')

            for n in range(2):
                if not n:
                    page.get_by_role('button', name='Connect TCP').click()
                else:
                    entry.focus()
                    page.keyboard.type('connect tcp')
                    page.keyboard.press('Enter')
                dialog = page.get_by_role('dialog', name='Connect TCP')
                expect(dialog.locator('input[type=password]')).to_have_count(0)
                expect(dialog.get_by_text('Manufacturer Data')).to_have_count(0)
                expect(dialog.get_by_label('TCP port')).to_have_value('2324')
                dialog.get_by_label('Host name or IP address').fill('bridge.example.ts.net')
                dialog.get_by_label('Profile').select_option('Fixture')
                dialog.get_by_role('button', name='Connect', exact=True).click()
                expect(status).to_have_text('TCP · awaiting MSH')
                entry.focus()
                page.keyboard.press('z')
                page.evaluate('tcpFixture.releasePrompt()')
                expect(status).to_have_text('TCP · MSH')
                expect(rows.get_by_text(TOKEN, exact=True).last).to_be_visible()
                entry.focus()
                page.keyboard.press('x')
                page.wait_for_function('(count) => tcpFixture.inputs.length >= count', arg=n + 1)
                assert page.evaluate('tcpFixture.inputs') == [ord('x')] * (n + 1)
                page.keyboard.press('Control+BracketRight')
                expect(status).to_have_text('Local')

            calls = page.evaluate('tcpFixture.calls')
            assert {call['name'] for call in calls} == {'BpmTcpSocket'}, calls
            assert [call['method'] for call in calls].count('close') == 2, calls
            assert len(hello) == 2 and hello[0] != hello[1], hello
            assert len(peers) == 2 and all(peer.seq == 2 for peer in peers.values())
            assert not errors, errors
            print('PASS: web disabled; Android-proxy toolbar and command; saved Profile, no BLE, prompt gate, exact DATA, local escape and fresh reconnect.')
        finally:
            browser.close()


def main():
    dist = Path(__file__).resolve().parents[2] / 'dist'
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
