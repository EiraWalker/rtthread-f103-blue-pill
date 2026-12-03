import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';

export function createTerminal(mount: HTMLElement, onInput: (input: string) => void,
                               onBinary: (input: string) => void) {
  const terminal = new Terminal({
    convertEol: false, cursorBlink: true, scrollback: 1500,
    fontFamily: 'Cascadia Code, Consolas, monospace',
    fontSize: 14, theme: { background: '#11161d', foreground: '#deebf5', cursor: '#80dfbf' },
  });
  const fit = new FitAddon();
  terminal.loadAddon(fit);
  terminal.open(mount);
  terminal.onData(onInput);
  terminal.onBinary(onBinary);
  // Keep xterm clipboard shortcuts and native selection as defaults.
  const layout = new ResizeObserver(() => { if (mount.clientWidth && mount.clientHeight) fit.fit(); });
  layout.observe(mount);
  fit.fit();
  return terminal;
}

export function safeText(value: string): string {
  // Only host metadata goes through here; remote byte output remains untouched.
  return value.replace(/[\p{Cc}\p{Cf}]/gu, '\uFFFD').slice(0, 180);
}
