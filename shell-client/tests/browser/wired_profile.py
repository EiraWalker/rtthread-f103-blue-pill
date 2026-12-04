"""Drive wired BLE Profile pairing in Chrome with a fake serial board, no hardware."""

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from threading import Thread

from playwright.sync_api import expect, sync_playwright


BOARD = r"""(() => {
  const fixture = window.wiredFixture = {mode: 'unconfigured', choices: [], ports: [], ble: [], leaked: false};
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();
  const scan = name => {
    fixture.ble.push(name);
    throw new Error('Wired provisioning must not touch Bluetooth.');
  };
  Object.defineProperty(navigator, 'bluetooth', { value: {
    requestDevice: () => scan('requestDevice'), requestLEScan: () => scan('requestLEScan'),
    getDevices: () => scan('getDevices'),
  }});
  const serial = new EventTarget();
  serial.getPorts = async () => [];
  const port = new EventTarget();  // Re-use the same physical port for each chooser.
  port.getInfo = () => ({usbVendorId: 0x1209, usbProductId: 0x0001});
  let opened = false;
  port.open = async options => {
    if (opened) throw new Error('A previous serial session still owns the port.');
    opened = true;
    const trace = {options, commands: [], prompts: 0, hiddenBytes: 0, keyWrites: 0, key: null, declines: 0, unexpected: [],
                   cancelled: 0, aborted: 0, closes: 0, unlocked: false};
    fixture.ports.push(trace);
    const mode = fixture.mode;
    const legacy = mode.startsWith('legacy-');
    let configured = ['legacy-configured', 'detach-review', 'bad-review-output'].includes(mode);
    let controller, ready = false, hidden = false, replacement = false, line = '', timer;
    const receive = (...chunks) => {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
    };
    // Emit the result and partial prompt first; commands must wait for the full native prompt.
    const prompt = (sync = false) => {
      clearTimeout(timer);
      ready = false;
      if (sync) receive('\r\n@PRO', 'FILE1 READY\r', '\n');
      receive('\r\nms');
      timer = setTimeout(() => { ready = true; trace.prompts++; receive('h >'); }, 30);
    };
    port.readable = new ReadableStream({
      start(value) { controller = value; prompt(); },
      cancel() { trace.cancelled++; clearTimeout(timer); },
    });
    port.writable = new WritableStream({
      write(bytes) {
        for (const character of decoder.decode(bytes, {stream: true})) {
          if (character === '\x15') {
            trace.commands.push('Ctrl+U');
            line = '';
            hidden = false;
            prompt(mode !== 'missing-ready');
            continue;
          }
          if (character === '\x03') {
            trace.commands.push('Ctrl+C');
            if (!hidden) trace.unexpected.push('host canceled without a proven hidden prompt');
            line = '';
            hidden = false;
            prompt();
            continue;
          }
          if (character === '\n') { trace.unexpected.push('host used LF instead of CR'); continue; }
          if (character !== '\r') {
            if (hidden) trace.hiddenBytes++;
            line += character;
            continue;
          }
          const command = line;
          line = '';
          if (hidden) {
            hidden = false;
            trace.keyWrites++;
            if (!/^[0-9a-f]{64}$/.test(command)) {
              trace.unexpected.push('hidden input is not 64 lowercase hex digits');
              receive('\r\nble: invalid key');
            } else {
              trace.key = command;
              configured = true;
              // Echo mode simulates disclosure by a faulty board after writing the key.
              if (mode === 'echo-key') receive('\r\n', command.slice(0, 29), command.slice(29), '\r\n');
              if (mode === 'hold-save') {
                fixture.ack = () => { receive('\r\nble: configuration saved'); prompt(); };
                continue;
              }
              receive('\r\nble: configuration saved');
            }
            prompt();
            continue;
          }
          if (replacement) {
            replacement = false;
            if (command !== 'n') {
              trace.unexpected.push('replacement was not declined');
              continue;
            }
            trace.commands.push('n');
            trace.declines++;
            fixture.declineAck = () => { receive('ble: key replacement canceled'); prompt(); };
            continue;
          }
          if (command === '') { trace.unexpected.push('host sent a blank command'); continue; }
          const known = ['ble profile', 'ble key status', 'ble key set'].includes(command);
          trace.commands.push(known ? command : '<unexpected input>');
          if (!ready || !known) {
            trace.unexpected.push(!ready ? 'command before full prompt' : 'unknown command');
            continue;
          }
          ready = false;
          receive(command, '\r\n');  // Native shell echo, but no hidden-input echo in normal firmware.
          switch (command) {
            case 'ble profile':
              receive('@PRO', 'FILE1 MFG ', mode === 'bad-profile' ? '5844z' : mode === 'busy' ? 'busy' : '584422345000000F');
              prompt();
              break;
            case 'ble key status':
              receive(configured ? 'ble: key configured' : 'ble: key not configured');
              prompt();
              break;
            case 'ble key set': {
              if (!legacy && (configured || mode === 'late-configured')) {
                configured = true;
                receive('ble: replace existing key? (y/n)\r');
                timer = setTimeout(() => { replacement = true; receive('\n'); }, 30);
                break;
              }
              // In the legacy race a key now exists, but `set` opens the same hidden input.
              if (mode === 'legacy-race') configured = true;
              const purpose = legacy ? '' : ' for initial PSK';
              receive(`ble: enter 64 hex digits${purpose}, then Enter (hidden); Ctrl+C can`);
              timer = setTimeout(() => { hidden = true; receive('cels\r\n'); }, 30);
              break;
            }
          }
        }
      },
      abort() { trace.aborted++; },
    });
    port.setSignals = async signals => { trace.signals = signals; };
    fixture.detach = () => port.dispatchEvent(new Event('disconnect'));
    fixture.unsolicited = () => receive('Unexpected board diagnostic\r\n');
    port.close = async () => {
      trace.unlocked = !port.readable.locked && !port.writable.locked;
      trace.closes++;
      clearTimeout(timer);
      opened = false;
      port.readable = port.writable = null;
      if (!trace.unlocked) throw new Error('Serial closed before both streams were unlocked.');
    };
  };
  serial.requestPort = async () => {
    const active = navigator.userActivation.isActive;
    fixture.choices.push(active);
    if (!active) throw new DOMException('Missing user gesture.', 'SecurityError');
    if (fixture.mode === 'cancel-chooser') throw new DOMException('Fixture cancelled.', 'NotFoundError');
    if (fixture.mode === 'hold-chooser') await new Promise(resolve => { fixture.selectPort = resolve; });
    return port;
  };
  Object.defineProperty(navigator, 'serial', { value: serial });
  const transaction = IDBDatabase.prototype.transaction;
  IDBDatabase.prototype.transaction = function (stores, mode, options) {
    if (this.name === 'shell-client-credentials-v3' && fixture.mode === 'deny-storage' && mode === 'readwrite') {
      throw new DOMException('Fixture denied storage.', 'QuotaExceededError');
    }
    return transaction.call(this, stores, mode, options);
  };
  const encrypt = SubtleCrypto.prototype.encrypt;
  SubtleCrypto.prototype.encrypt = async function (...args) {
    if (fixture.mode === 'slow-storage') await new Promise(resolve => { fixture.resumeStorage = resolve; });
    return encrypt.apply(this, args);
  };
  new MutationObserver(() => {
    const rendered = document.body?.innerText ?? '';
    if (fixture.ports.some(({key}) => key && rendered.includes(key))) fixture.leaked = true;
  }).observe(document, {subtree: true, characterData: true, childList: true});
})();"""


STORED = """async () => {
  const database = await new Promise((resolve, reject) => {
    const request = indexedDB.open('shell-client-credentials-v3');
    request.onupgradeneeded = () => request.transaction.abort();
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
  try {
    return await new Promise((resolve, reject) => {
      const tx = database.transaction('credentials', 'readonly');
      const request = tx.objectStore('credentials').getAll();
      tx.oncomplete = () => resolve(request.result.map(record => ({
        name: record.name, uid: record.uid ?? null, manufacturerData: record.manufacturerData,
        fields: Object.keys(record).sort(), algorithm: record.key.algorithm.name,
        extractable: record.key.extractable, iv: record.iv.length, ciphertext: record.ciphertext.length,
      })));
      tx.onabort = () => reject(tx.error);
    });
  } finally { database.close(); }
}"""


class Pairing:
    def __init__(self, page):
        self.page = page
        self.keys = page.get_by_role('button', name='Keys', exact=True)
        self.serial = page.get_by_role('dialog', name='Pair BLE Profile over Serial', exact=True)
        self.save = page.get_by_role('dialog', name='Save BLE Profile', exact=True)
        self.rows = page.locator('.xterm-rows')
        self.console = []
        self.errors = []
        page.on('console', lambda msg: self.console.append(msg.text))
        page.on('pageerror', lambda error: self.errors.append(str(error)))

    def start(self, mode='unconfigured', baud=None):
        self.page.evaluate('(mode) => { window.wiredFixture.mode = mode; }', mode)
        self.keys.click()
        menu = self.page.get_by_role('dialog', name='Local credentials', exact=True)
        menu.get_by_label('Action').select_option('pair')
        menu.get_by_role('button', name='Confirm', exact=True).click()
        expect(self.serial).to_be_visible()
        if baud is not None:
            self.serial.get_by_label('Baud rate').fill(str(baud))
        return self.serial.get_by_role('button', name='Choose device', exact=True)

    def finish(self, choice_count, port_count):
        expect(self.keys).to_be_enabled(timeout=10000)
        expect(self.serial).not_to_be_visible()
        expect(self.save).not_to_be_visible()
        fixture = self.page.evaluate('window.wiredFixture')
        assert fixture['choices'] == [True] * choice_count, fixture['choices']
        assert len(fixture['ports']) == port_count, 'unexpected number of serial opens'
        assert not fixture['ble'], fixture['ble']
        assert not fixture['leaked'], 'a provisioned key was rendered in text'
        for opened in fixture['ports']:
            assert not opened['unexpected'], opened['unexpected']
            assert (opened['cancelled'], opened['aborted'], opened['closes'], opened['unlocked']) == (1, 1, 1, True), (
                'serial streams or port leaked')
            if opened['key']:
                assert not any(opened['key'] in log for log in self.console + self.errors), (
                    'a provisioned key was logged')
        assert not self.errors, self.errors
        return fixture['ports'][-1] if port_count else {}

    def command(self, text):
        expect(self.keys).to_be_enabled()
        self.page.get_by_role('textbox', name='Terminal input').focus()
        self.page.keyboard.type(text)
        self.page.keyboard.press('Enter')

    def export(self, name):
        self.command(f'key export-profile {name}')
        auth = self.page.get_by_role('dialog', name='Key export-profile', exact=True)
        auth.get_by_role('button', name='Authorize export', exact=True).click()
        exported = self.page.get_by_role('dialog', name='Export Profile (temporary)', exact=True)
        field = exported.get_by_label('Exported Profile JSON')
        expect(field).to_have_attribute('type', 'password')
        result = json.loads(field.input_value())
        exported.get_by_role('button', name='Hide', exact=True).click()
        expect(exported).not_to_be_visible()
        return result

    def name(self, name):
        self.save.get_by_label(re.compile(r'\bname\b', re.I)).fill(name)

    def submit(self):
        self.save.get_by_role('button', name='Save Profile', exact=True).click()


READ_COMMANDS = ['Ctrl+U', 'ble profile', 'ble key status']
PROVISION_COMMANDS = [*READ_COMMANDS, 'ble key status', 'ble key set']
EDITED = {'companyIdentifier': 0x4321, 'dataPrefix': 'cafe', 'mask': 'ff00'}
RECORD_FIELDS = ['ciphertext', 'iv', 'key', 'manufacturerData', 'name', 'uid', 'version']
UID = '00112233445566778899aabb'
EXISTING_KEY = 'b7' * 32  # Synthetic, never used with a physical device.


def verify(page, url):
    page.set_default_timeout(7000)
    page.add_init_script(BOARD)
    pairing = Pairing(page)
    page.goto(url, timeout=15000)

    pairing.start()
    pairing.serial.get_by_role('button', name='Cancel', exact=True).click()
    pairing.finish(0, 0)

    pairing.start('cancel-chooser').click()
    pairing.finish(1, 0)

    pairing.start().click()
    expect(pairing.save).to_be_visible()
    pairing.save.get_by_role('button', name='Cancel', exact=True).click()
    trace = pairing.finish(2, 1)
    assert trace['commands'] == READ_COMMANDS, trace['commands']
    assert trace['keyWrites'] == 0, 'cancel sent a key'
    pairing.command('key list')
    expect(pairing.rows.get_by_text('No stored credentials.', exact=True)).to_be_visible()

    pairing.start('hold-save', baud=57600).click()
    expect(pairing.save).to_be_visible()
    expect(pairing.save.get_by_label(re.compile(r'\bPSK\b'))).to_have_count(0)
    toggle = pairing.save.get_by_role('checkbox', name='Manufacturer Data Filter')
    company = pairing.save.get_by_label('Company Identifier', exact=False)
    prefix = pairing.save.get_by_label('Data Prefix', exact=False)
    mask = pairing.save.get_by_label('Mask', exact=False)
    expect(toggle).to_be_checked()
    expect(company).to_have_value('17496')
    expect(prefix).to_have_value('22345000000f')
    expect(mask).to_have_value('')
    company.fill('0x4321')
    prefix.fill('cafe')
    mask.fill('ff')
    pairing.name('wired-new')
    pairing.save.get_by_label(re.compile(r'\bUID\b')).fill(UID)
    pairing.submit()
    expect(pairing.save).to_be_visible()
    assert page.evaluate('window.wiredFixture.ports.at(-1).keyWrites') == 0, 'invalid filter sent a key'
    mask.fill('ff00')
    pairing.submit()
    success = pairing.rows.get_by_text(re.compile(r'BLE Profile saved\.$'))
    page.wait_for_function('typeof window.wiredFixture.ack === "function"')
    expect(success).to_have_count(0)
    expect(pairing.keys).to_be_disabled()
    expect(page.get_by_role('button', name='Connect Serial')).to_be_disabled()
    expect(page.get_by_role('button', name='Connect BLE')).to_be_disabled()
    assert page.evaluate(STORED) == [dict(name='wired-new', uid=UID, manufacturerData=EDITED,
                                        fields=RECORD_FIELDS, algorithm='AES-GCM', extractable=False,
                                        iv=12, ciphertext=48)], 'profile was not encrypted before receipt'
    page.evaluate('window.wiredFixture.ack()')
    expect(success.last).to_be_visible()
    trace = pairing.finish(3, 2)
    assert trace['options'] == {'baudRate': 57600, 'dataBits': 8, 'stopBits': 1,
                                'parity': 'none', 'flowControl': 'none'}, trace['options']
    assert trace['signals'] == {'dataTerminalReady': False, 'requestToSend': False}, trace['signals']
    assert trace['commands'] == PROVISION_COMMANDS, trace['commands']
    assert trace['prompts'] == 5, 'success did not wait for the final native prompt'
    assert trace['keyWrites'] == 1, 'new board did not receive exactly one key'
    generated = trace['key']
    assert generated and re.fullmatch('[0-9a-f]{64}', generated), 'expected a generated lowercase PSK'
    assert generated not in pairing.rows.inner_text(), 'provisioned key reached terminal'

    page.reload()
    profile = pairing.export('wired-new')
    assert profile.pop('psk') == generated, 'reloaded key differs from the provisioned key'
    assert profile == {'version': 1, 'name': 'wired-new', 'uid': UID, 'manufacturerData': EDITED}, profile
    pairing.finish(0, 0)

    pairing.start('legacy-configured').click()
    expect(pairing.save).to_be_visible()
    pairing.name('wired-configured')
    password = pairing.save.get_by_label(re.compile(r'\bPSK\b'))
    expect(password).to_have_attribute('type', 'password')
    expect(password).to_have_value('')
    password.fill(EXISTING_KEY)
    password_node = password.element_handle()
    pairing.submit()
    expect(success.last).to_be_visible()
    trace = pairing.finish(1, 1)
    assert trace['commands'] == READ_COMMANDS, trace['commands']
    assert trace['keyWrites'] == 0, 'configured board was rotated'
    assert password_node.evaluate('(input) => !input.isConnected && input.value === ""'), 'masked field was not cleared'
    profile = pairing.export('wired-configured')
    assert profile.pop('psk') == EXISTING_KEY, 'configured profile did not retain the supplied key'
    assert profile == {'version': 1, 'name': 'wired-configured',
                       'manufacturerData': {'companyIdentifier': 0x4458, 'dataPrefix': '22345000000f'}}, profile
    assert EXISTING_KEY not in pairing.rows.inner_text(), 'existing key reached terminal'
    assert not any(EXISTING_KEY in log for log in pairing.console + pairing.errors), 'existing key was logged'

    pairing.start('bad-profile').click()
    trace = pairing.finish(2, 2)
    assert trace['commands'] == ['Ctrl+U', 'ble profile'], trace['commands']
    assert trace['keyWrites'] == 0, 'bad profile wrote a key'

    pairing.start('deny-storage').click()
    expect(pairing.save).to_be_visible()
    pairing.name('wired-unsaved')
    pairing.submit()
    trace = pairing.finish(3, 3)
    assert trace['commands'] == [*PROVISION_COMMANDS, 'Ctrl+C'], trace['commands']
    assert trace['keyWrites'] == 0, 'storage failure must not change the board key'
    assert sorted(record['name'] for record in page.evaluate(STORED)) == ['wired-configured', 'wired-new']

    pairing.start('echo-key').click()
    expect(pairing.save).to_be_visible()
    pairing.name('wired-unconfirmed')
    pairing.submit()
    trace = pairing.finish(4, 4)
    assert trace['commands'] == PROVISION_COMMANDS, trace['commands']
    assert trace['keyWrites'] == 1, 'did not exercise malformed board acknowledgement'
    assert trace['key'] not in pairing.rows.inner_text(), 'faulty board echo reached terminal'
    expect(success).to_have_count(1)  # Configured import only; the malformed reply is not success.
    assert pairing.export('wired-unconfirmed')['psk'] == trace['key'], (
        'uncertain save lost the only local copy of the key sent to the board')

    pairing.start('busy').click()
    trace = pairing.finish(5, 5)
    assert trace['commands'] == ['Ctrl+U', 'ble profile'], trace['commands']
    assert trace['keyWrites'] == 0, 'busy board received a key'
    expect(pairing.rows.get_by_text(re.compile('Close the existing BLE link')).last).to_be_visible()

    pairing.start('missing-ready').click()
    trace = pairing.finish(6, 6)
    assert trace['commands'] == ['Ctrl+U'], trace['commands']

    pairing.start('late-configured').click()
    expect(pairing.save).to_be_visible()
    pairing.name('wired-late-configured')
    before_refusal = page.evaluate(STORED)
    uncertain = pairing.rows.get_by_text(re.compile(r'^Encrypted Profile retained;'))
    uncertain_count = uncertain.count()
    pairing.submit()
    page.wait_for_function('typeof window.wiredFixture.declineAck === "function"')
    already_configured = pairing.rows.get_by_text('A BLE key is already configured.', exact=True)
    expect(already_configured).to_have_count(0)
    expect(pairing.keys).to_be_disabled()
    page.evaluate('window.wiredFixture.declineAck()')
    expect(already_configured).to_be_visible()
    trace = pairing.finish(7, 7)
    assert trace['commands'] == [*PROVISION_COMMANDS, 'n'], trace['commands']
    assert trace['prompts'] == 5, 'refusal did not wait for the final native prompt'
    assert (trace['declines'], trace['keyWrites']) == (1, 0), 'replacement was not safely declined'
    assert page.evaluate(STORED) == before_refusal, 'replacement refusal created an unused Profile'
    expect(uncertain).to_have_count(uncertain_count)
    expect(success).to_have_count(1)  # Declining replacement must not report a new save.

    pairing.start('legacy-race').click()
    expect(pairing.save).to_be_visible()
    pairing.name('wired-legacy-refused')
    pairing.submit()
    trace = pairing.finish(8, 8)
    expect(pairing.rows.get_by_text(re.compile(r'Legacy BLE firmware: no key written\.'))).to_be_visible()
    assert trace['commands'] == PROVISION_COMMANDS, trace['commands']
    assert (trace['hiddenBytes'], trace['keyWrites']) == (0, 0), 'legacy hidden prompt received input'
    assert page.evaluate(STORED) == before_refusal, 'legacy refusal persisted a candidate Profile'
    expect(uncertain).to_have_count(uncertain_count)
    expect(success).to_have_count(1)

    pairing.start('slow-storage').click()
    expect(pairing.save).to_be_visible()
    pairing.name('wired-late-storage')
    pairing.submit()
    page.wait_for_function('typeof window.wiredFixture.resumeStorage === "function"')
    trace = pairing.finish(9, 9)
    assert trace['commands'] == [*PROVISION_COMMANDS, 'Ctrl+C'], trace['commands']
    assert trace['keyWrites'] == 0, 'timeout sent a key before storage finished'
    assert page.evaluate(STORED) == before_refusal, 'paused storage already committed'
    page.evaluate('window.wiredFixture.resumeStorage()')
    page.wait_for_function("document.querySelector('.xterm-rows').textContent.includes("
                           "'Encrypted Profile saved after pairing stopped; its key was not sent to the board.')")
    assert 'wired-late-storage' in {record['name'] for record in page.evaluate(STORED)}, 'late commit was not retained'


def verify_cancellation(context, url):
    page = context.new_page()
    page.add_init_script(BOARD)
    page.goto(url)
    pairing = Pairing(page)
    pairing.start('hold-chooser').click()
    page.wait_for_function('Boolean(wiredFixture.selectPort)')
    page.evaluate("window.dispatchEvent(new Event('pagehide')); wiredFixture.selectPort()")
    pairing.finish(1, 0)

    for count, (mode, trigger) in enumerate([('detach-review', 'detach'), ('bad-review-output', 'unsolicited')], 1):
        pairing.start(mode).click()
        expect(pairing.save).to_be_visible()
        password = pairing.save.get_by_label('Existing PSK', exact=False)
        password.fill('a' * 64)  # Synthetic value; no real key or hardware.
        handle = password.element_handle()
        page.evaluate(f'wiredFixture.{trigger}()')
        trace = pairing.finish(count + 1, count)
        assert handle.evaluate("input => input.value === '' && !input.isConnected"), f'{mode} retained masked input'
        assert not trace['keyWrites'], f'{mode} sent a key'
    page.close()


def verify_cross_tab_provisioning(context, url):
    page = context.new_page()
    second = context.new_page()
    page.add_init_script(BOARD)
    second.add_init_script(BOARD)
    page.goto(url)
    second.goto(url)
    pairing, other = Pairing(page), Pairing(second)
    name = 'wired-shared'

    page.bring_to_front()
    pairing.start('hold-save').click()
    expect(pairing.save).to_be_visible()
    pairing.name(name)
    pairing.submit()
    page.wait_for_function('Boolean(wiredFixture.ack)')
    second.bring_to_front()
    stored_before = [record for record in second.evaluate(STORED) if record['name'] == name]
    assert len(stored_before) == 1, 'key was sent before encrypted Profile committed'

    for action, button in [('delete', 'Delete key'), ('replace', 'Confirm')]:
        other.command(f'key {action} {name}')
        dialog = second.get_by_role('dialog', name=f'Key {action}', exact=True)
        if action == 'replace':
            dialog.get_by_label('32-byte PSK', exact=False).fill('b' * 64)
        dialog.get_by_role('button', name=button, exact=True).click()
        expect(other.keys).to_be_enabled()
        assert not other.rows.get_by_text(f'Key {action} complete.', exact=False).count(), f'{action} bypassed provisioning guard'

    page.evaluate('wiredFixture.ack()')
    trace = pairing.finish(1, 1)
    assert trace['commands'] == PROVISION_COMMANDS and trace['keyWrites'] == 1
    assert other.export(name)['psk'] == trace['key'], 'stored Profile no longer matches the board'
    other.command(f'key delete {name}')
    second.get_by_role('dialog', name='Key delete', exact=True).get_by_role('button', name='Delete key').click()
    expect(other.keys).to_be_enabled()
    assert not any(record['name'] == name for record in second.evaluate(STORED)), 'lock was not released after save'
    second.close()
    page.close()


def run(url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', args=['--mute-audio'])
        try:
            context = browser.new_context()
            page = context.new_page()
            try:
                verify(page, url)
            finally:
                page.close()
            verify_cancellation(context, url)
            verify_cross_tab_provisioning(context, url)
        finally:
            browser.close()
    print('PASS: wired chooser gesture, READY gating, editable filter, encrypted reload, legacy configured-key import, '
          'legacy hidden-prompt refusal, replacement refusal, cancellation, busy/malformed replies, storage '
          'failure/timeout, echoed-key redaction, late chooser, detach cleanup and cross-tab guard (fake board).')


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
