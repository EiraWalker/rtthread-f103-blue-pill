import { Terminal, type ITheme } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';

// Windows Terminal's Campbell palette (microsoft/terminal, MIT). The three
// shared colors come from the same tokens as the Web and Android chrome.
function campbellTheme(mount: HTMLElement): ITheme {
  const style = getComputedStyle(mount);
  const background = style.getPropertyValue('--terminal-background').trim();
  const foreground = style.getPropertyValue('--terminal-foreground').trim();
  const brightCyan = style.getPropertyValue('--accent').trim();
  return {
    background, foreground, cursor: '#FFFFFF', cursorAccent: background,
    selectionBackground: '#FFFFFF', selectionForeground: '#000000',
    black: background, red: '#C50F1F', green: '#13A10E', yellow: '#C19C00',
    blue: '#0037DA', magenta: '#881798', cyan: '#3A96DD', white: foreground,
    brightBlack: '#767676', brightRed: '#E74856', brightGreen: '#16C60C',
    brightYellow: '#F9F1A5', brightBlue: '#3B78FF', brightMagenta: '#B4009E',
    brightCyan, brightWhite: '#F2F2F2',
  };
}

export function createTerminal(mount: HTMLElement, onInput: (input: string) => void,
                               onBinary: (input: string) => void) {
  const terminal = new Terminal({
    convertEol: false, cursorBlink: true, cursorStyle: 'bar', cursorInactiveStyle: 'bar', scrollback: 1500,
    fontFamily: '"Maple Mono Normal NF CN", "Cascadia Mono", Consolas, monospace',
    fontSize: 16, theme: campbellTheme(mount),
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
