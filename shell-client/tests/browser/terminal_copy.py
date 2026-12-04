"""Exercise terminal copy shortcuts with real xterm selection in Chromium."""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
from threading import Thread

from playwright.sync_api import expect, sync_playwright


TOKEN = 'copyprobe'
COPY_ERROR = 'Could not copy to the clipboard.'


def select_word(page, word=TOKEN):
    x, y = page.locator('.xterm-rows').evaluate('''(rows, word) => {
      const walker = document.createTreeWalker(rows, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) {
        const node = walker.currentNode;
        const index = node.data.indexOf(word);
        if (index === -1) continue;
        const range = new Range();
        range.setStart(node, index);
        range.setEnd(node, index + word.length);
        const rect = range.getBoundingClientRect();
        return [rect.left + rect.width / 2, rect.top + rect.height / 2];
      }
      throw new Error('Expected word is absent from terminal rows');
    }''', word)
    page.mouse.dblclick(x, y)
    expect(page.locator('.xterm-selection div').first).to_be_visible()
    expect(page.get_by_role('textbox', name='Terminal input')).to_be_focused()


def verify(page, url):
    page.goto(url, timeout=15000)
    terminal = page.get_by_role('textbox', name='Terminal input')
    rows = page.locator('.xterm-rows')
    terminal.focus()
    page.keyboard.type(TOKEN)
    expect(rows.get_by_text(f'local /> {TOKEN}', exact=True)).to_be_visible()
    select_word(page)
    page.keyboard.press('Control+c')
    page.wait_for_function('(text) => navigator.clipboard.readText().then(value => value === text)', arg=TOKEN, timeout=2000)
    expect(rows.get_by_text(f'local /> {TOKEN}', exact=True)).to_be_visible()

    page.evaluate("navigator.clipboard.writeText('untouched')")
    page.keyboard.press('Control+Insert')
    page.wait_for_function('(text) => navigator.clipboard.readText().then(value => value === text)', arg=TOKEN, timeout=2000)

    page.evaluate('''() => {
      const clipboard = navigator.clipboard;
      window.setCopyFailure = mode => Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: mode === 'missing' ? undefined : mode === 'reject' ? {
          writeText: () => Promise.reject(new DOMException('fixture rejection', 'NotAllowedError')),
        } : clipboard,
      });
    }''')
    for mode, shortcut in [('reject', 'Control+c'), ('missing', 'Control+Insert')]:
        page.evaluate('setCopyFailure', mode)
        page.keyboard.press(shortcut)
        expect(page.locator('#terminal').get_by_text(COPY_ERROR, exact=True)).to_be_visible()
        expect(rows.get_by_text(f'local /> {TOKEN}', exact=True)).to_be_visible()
        expect(page.locator('.xterm-selection div').first).to_be_visible()
        page.evaluate('setCopyFailure', 'restore')
        page.keyboard.press('Control+c')
        expect(page.locator('#terminal').get_by_text(COPY_ERROR, exact=True)).not_to_be_visible()

    toolbar = page.get_by_role('button', name='Ctrl+C', exact=True)
    interrupts = rows.locator(':scope > div').filter(has_text=re.compile(r'\^C'))
    expect(interrupts).to_have_count(0)
    toolbar.click()
    expect(interrupts).to_have_count(1)
    page.keyboard.type('discard-me')
    page.keyboard.press('Control+Insert')
    expect(rows.get_by_text('local /> discard-me', exact=True)).to_be_visible()
    page.keyboard.press('Control+c')
    expect(interrupts).to_have_count(2)
    expect(rows).to_contain_text('discard-me^C')

    # A non-secret text input in the actual app modal keeps native copy.
    page.keyboard.type('key generate')
    page.keyboard.press('Enter')
    dialog = page.get_by_role('dialog', name='Key generate')
    name = dialog.get_by_label('Credential name')
    name.fill('this-is-a-dialog-field')
    name.select_text()
    page.keyboard.press('Control+c')
    page.wait_for_function("navigator.clipboard.readText().then(value => value === 'this-is-a-dialog-field')", timeout=2000)
    expect(interrupts).to_have_count(2)
    expect(name).to_be_focused()


def verify_android_bridge(page, url):
    # Exercise the real Capacitor JS proxy, replacing only its native endpoint.
    page.add_init_script('''(() => {
      window.androidBridge = {};
      window.clipboardCalls = [];
      window.Capacitor = {
        PluginHeaders: [{name: 'Clipboard', methods: [{name: 'write', rtype: 'promise'}]}],
        nativePromise(plugin, method, options) {
          clipboardCalls.push({plugin, method, options});
          return window.clipboardDenied ? Promise.reject(new Error('fixture rejection')) : Promise.resolve();
        },
      };
      Object.defineProperty(navigator, 'clipboard', {value: undefined});
    })();''')
    page.goto(url, timeout=15000)
    page.get_by_role('textbox', name='Terminal input').focus()
    page.keyboard.type(TOKEN)
    rows = page.locator('.xterm-rows')
    expect(rows.get_by_text(f'local /> {TOKEN}', exact=True)).to_be_visible()
    select_word(page)
    page.keyboard.press('Control+c')
    page.wait_for_function('clipboardCalls.length === 1', timeout=2000)
    assert page.evaluate('clipboardCalls[0]') == {
        'plugin': 'Clipboard', 'method': 'write', 'options': {'string': TOKEN},
    }
    page.evaluate('window.clipboardDenied = true')
    page.keyboard.press('Control+Insert')
    expect(page.locator('#terminal').get_by_text(COPY_ERROR, exact=True)).to_be_visible()
    assert page.evaluate('clipboardCalls.length') == 2
    expect(rows.get_by_text(f'local /> {TOKEN}', exact=True)).to_be_visible()


def run(url):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', args=['--mute-audio'])
        context = browser.new_context(permissions=['clipboard-read', 'clipboard-write'], viewport={'width': 620, 'height': 780})
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        try:
            verify(page, url)
            native_page = browser.new_context(viewport={'width': 620, 'height': 780}).new_page()
            native_page.on('pageerror', lambda error: errors.append(str(error)))
            verify_android_bridge(native_page, url)
            assert not errors, errors
        finally:
            browser.close()
    print('PASS: terminal copy, interrupt, dialog isolation and mocked Android clipboard bridge.')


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
