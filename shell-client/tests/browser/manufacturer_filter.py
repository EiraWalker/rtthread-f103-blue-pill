"""Drive the built app in Chrome with a fake chooser; no BLE radio or board required."""

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from threading import Thread

from playwright.sync_api import expect, sync_playwright


CHOOSER = """(() => {
  const calls = window.chooserCalls = [];
  const fakeBle = window.fakeBle = { hold: false, writes: 0, disconnects: 0 };
  const tx = { properties: { write: true }, async writeValueWithResponse() { fakeBle.writes++; } };
  const rx = Object.assign(new EventTarget(), { properties: { notify: true }, async startNotifications() {} });
  const device = Object.assign(new EventTarget(), { name: 'Synthetic peripheral', id: 'fake', gatt: {
    async connect() { return this; }, disconnect() { fakeBle.disconnects++; },
    async getPrimaryService() { return { async getCharacteristic(id) { return id.startsWith('0000ffe1') ? tx : rx; } }; },
  }});
  Object.defineProperty(navigator, 'bluetooth', { value: {
    requestDevice(options) {
      const entries = options.filters?.[0]?.manufacturerData;
      calls.push({
        active: navigator.userActivation.isActive,
        acceptAll: options.acceptAllDevices ?? false,
        filters: entries?.map(({ companyIdentifier, dataPrefix, mask }) => ({
          companyIdentifier,
          ...(dataPrefix === undefined ? {} : { dataPrefix: Array.from(dataPrefix) }),
          ...(mask === undefined ? {} : { mask: Array.from(mask) }),
        })) ?? [],
      });
      if (fakeBle.hold) return new Promise(resolve => { fakeBle.select = () => resolve(device); });
      throw new DOMException('Fixture cancelled the chooser.', 'NotFoundError');
    },
  }});
})();"""


def verify(page, url):
    page.set_default_timeout(4000)
    page.add_init_script(CHOOSER)
    page.goto(url, timeout=15000)
    rows = page.locator('.xterm-rows')

    def command(text, target=page):
        expect(target.get_by_role('button', name='Keys', exact=True)).to_be_enabled()
        target.get_by_role('textbox', name='Terminal input').focus()
        target.keyboard.type(text)
        target.keyboard.press('Enter')

    def imported(profile):
        command('key import-profile')
        dialog = page.get_by_role('dialog', name='Key import-profile')
        dialog.get_by_label('Profile JSON').fill(json.dumps(profile))
        dialog.get_by_role('button', name='Confirm').click()
        expect(rows.get_by_text('Key import-profile complete.', exact=True).last).to_be_visible()

    def export_fields():
        dialog = page.get_by_role('dialog', name='Export Profile (temporary)')
        field = dialog.get_by_label('Exported Profile JSON')
        expect(field).to_have_attribute('type', 'password')
        dialog.get_by_role('button', name='Reveal for copying').click()
        result = json.loads(field.input_value())
        dialog.get_by_role('button', name='Hide').click()
        expect(dialog).not_to_be_visible()
        return result

    fixture = {'version': 1, 'name': 'filtered', 'psk': '2b' * 32,
               'uid': '00112233445566778899aabb',
               'manufacturerData': {'companyIdentifier': 0, 'dataPrefix': 'a001', 'mask': 'f00f'}}
    imported(fixture)
    imported({'version': 1, 'name': 'plain', 'psk': '3c' * 32})
    expect(page.get_by_role('button', name='Keys', exact=True)).to_be_enabled()
    page.reload()
    command('key export-profile filtered')
    page.get_by_role('dialog', name='Key export-profile').get_by_role('button', name='Authorize export').click()
    assert export_fields() == fixture

    common_name = 'shared ' + 'n' * 73
    longer = common_name + ' ' + 'z' * 47
    for name in (common_name, longer):
        imported({'version': 1, 'name': name, 'psk': '4d' * 32})
    command('key export-profile')
    authorize = page.get_by_role('dialog', name='Key export-profile')
    expect(authorize.get_by_role('combobox', name='Profile')).to_have_value('')
    authorize.get_by_role('combobox', name='Profile').select_option(value=longer)
    authorize.get_by_role('button', name='Authorize export').click()
    assert export_fields()['name'] == longer
    command('key delete')
    delete = page.get_by_role('dialog', name='Key delete')
    delete.get_by_role('combobox', name='Profile').select_option(value=longer)
    delete.get_by_role('button', name='Delete key').click()
    command('key export-profile')
    expect(authorize.get_by_role('option', name=longer, exact=True)).to_have_count(0)
    authorize.get_by_role('combobox', name='Profile').select_option(value=common_name)
    authorize.get_by_role('button', name='Authorize export').click()
    assert export_fields()['name'] == common_name

    clicked = page.get_by_role('button', name='Connect BLE', exact=True)
    dialog = page.get_by_role('dialog', name='Connect BLE')
    profile = dialog.get_by_role('combobox', name='Profile', exact=True)
    toggle = dialog.get_by_role('checkbox', name='Manufacturer Data Filter')
    company = dialog.get_by_label('Company Identifier', exact=False)
    prefix = dialog.get_by_label('Data Prefix', exact=False)
    mask = dialog.get_by_label('Mask', exact=False)
    choose = dialog.get_by_role('button', name='Choose device')

    def assert_call(count, *, identifier=None, data=None, bits=None):
        expect(dialog).not_to_be_visible()
        expect(clicked).to_be_enabled()
        calls = page.evaluate('window.chooserCalls')
        assert len(calls) == count, calls
        selector = [] if identifier is None else [dict(companyIdentifier=identifier,
            **({'dataPrefix': data} if data is not None else {}), **({'mask': bits} if bits is not None else {}))]
        assert calls[-1] == {'active': True, 'acceptAll': identifier is None, 'filters': selector}, calls[-1]

    clicked.click()
    expect(profile).to_have_value('filtered')
    expect(toggle).to_be_checked()
    expect(company).to_have_value('0')
    expect(prefix).to_have_value('a001')
    expect(mask).to_have_value('f00f')
    profile.select_option('plain')
    expect(toggle).not_to_be_checked()
    expect(company).to_be_hidden()
    profile.select_option('filtered')
    expect(toggle).to_be_checked()
    choose.click()
    assert_call(1, identifier=0, data=[160, 1], bits=[240, 15])

    command('connect ble --manufacturer-filter disable')
    expect(toggle).not_to_be_checked()
    choose.click()
    assert_call(2)

    command('connect ble --manufacturer-filter enable')
    profile.select_option('plain')
    expect(toggle).to_be_checked()
    choose.click()
    expect(dialog).to_be_visible()
    assert page.evaluate('window.chooserCalls.length') == 2
    company.fill('0x1234')
    prefix.fill('1011')
    mask.fill('ff')
    choose.click()
    expect(dialog).to_be_visible()
    expect(mask).to_be_focused()
    assert page.evaluate('window.chooserCalls.length') == 2
    mask.fill('ff00')
    choose.click()
    assert_call(3, identifier=0x1234, data=[16, 17], bits=[255, 0])

    clicked.click()
    profile.select_option('plain')
    expect(toggle).not_to_be_checked()
    dialog.get_by_role('button', name='Cancel').click()
    expect(dialog).not_to_be_visible()
    command('connect ble --manufacturer-filter invalid')
    expect(rows.get_by_text(re.compile('Usage: connect ble'))).to_be_visible()
    assert page.evaluate('window.chooserCalls.length') == 3

    command('key filter plain')
    edit = page.get_by_role('dialog', name='Profile Manufacturer Data Filter')
    edit.get_by_role('checkbox', name='Manufacturer Data Filter').check()
    edit.get_by_label('Company Identifier', exact=False).fill('65535')
    edit.get_by_role('button', name='Save').click()
    expect(rows.get_by_text('Key filter complete.', exact=True)).to_be_visible()
    page.reload()
    clicked.click()
    profile.select_option('plain')
    expect(toggle).to_be_checked()
    choose.click()
    assert_call(1, identifier=65535)

    command('key filter filtered')
    expect(edit.get_by_label('Data Prefix', exact=False)).to_have_value('a001')
    second = page.context.new_page()
    try:
        second.goto(url, timeout=15000)
        command('key filter filtered', second)
        other_edit = second.get_by_role('dialog', name='Profile Manufacturer Data Filter')
        other_edit.get_by_role('checkbox', name='Manufacturer Data Filter').uncheck()
        other_edit.get_by_role('button', name='Save').click()
        expect(second.locator('.xterm-rows').get_by_text('Key filter complete.', exact=True)).to_be_visible()
    finally:
        second.close()
    edit.get_by_label('Company Identifier', exact=False).fill('7')
    edit.get_by_role('button', name='Save').click()
    expect(rows.get_by_text(re.compile('Profile changed since the editor opened')).last).to_be_visible()
    command('key filter filtered')
    expect(edit.get_by_role('checkbox', name='Manufacturer Data Filter')).not_to_be_checked()
    edit.get_by_role('button', name='Cancel').click()

    page.evaluate('fakeBle.hold = true')
    clicked.click()
    profile.select_option('plain')
    choose.click()
    page.wait_for_function('typeof fakeBle.select === "function"')
    second = page.context.new_page()
    try:
        second.goto(url, timeout=15000)
        command('key filter plain', second)
        other_edit = second.get_by_role('dialog', name='Profile Manufacturer Data Filter')
        other_edit.get_by_label('Company Identifier', exact=False).fill('7')
        other_edit.get_by_role('button', name='Save').click()
        expect(second.locator('.xterm-rows').get_by_text('Key filter complete.', exact=True)).to_be_visible()
    finally:
        second.close()
    page.evaluate('fakeBle.select()')
    expect(rows.get_by_text(re.compile('Profile changed while connecting')).last).to_be_visible()
    expect(clicked).to_be_enabled()
    assert page.evaluate('[fakeBle.writes, fakeBle.disconnects]') == [0, 1], 'Stale selection did not fail before BPM1 HELLO'


def run(url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', args=['--mute-audio'])
        page = browser.new_context().new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        verify(page, url)
        assert not errors, errors
        print('PASS: Profile JSON, exact long names, IndexedDB reload, cross-tab edits and stale BLE selection, '
              'picker defaults/overrides, field validation, transient activation and no fallback (fake chooser).')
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
