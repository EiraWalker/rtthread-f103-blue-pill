import { Terminal, type ITheme } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import { Capacitor } from '@capacitor/core';
import { Clipboard } from '@capacitor/clipboard';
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

async function writeClipboard(text: string): Promise<void> {
  if (Capacitor.getPlatform() === 'android') await Clipboard.write({ string: text });
  else await navigator.clipboard.writeText(text);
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
  const copyStatus = document.createElement('output');
  copyStatus.className = 'terminal-copy-status';
  mount.append(copyStatus);
  let copyAttempt = 0;
  let copyingC = false;
  terminal.attachCustomKeyEventHandler((event) => {
    if (event.type !== 'keydown' || !event.ctrlKey || event.shiftKey || event.altKey || event.metaKey || event.isComposing) return true;
    const key = event.key.toLowerCase();
    if (key !== 'c' && key !== 'insert') return true;
    const text = terminal.getSelection();
    if (key === 'c') {
      // New remote output may clear the selection while a copy chord is held.
      if (!event.repeat) copyingC = Boolean(text);
      if (!text && !copyingC) return true;
    }
    event.preventDefault();
    if (text && !event.repeat) {
      const attempt = ++copyAttempt;
      copyStatus.value = '';
      void writeClipboard(text).catch(() => {
        if (attempt !== copyAttempt) return;
        copyStatus.value = 'Could not copy to the clipboard.';
        setTimeout(() => { if (attempt === copyAttempt) copyStatus.value = ''; }, 5000);
      });
    }
    return false;
  });
  const layout = new ResizeObserver(() => { if (mount.clientWidth && mount.clientHeight) fit.fit(); });
  layout.observe(mount);
  fit.fit();
  return terminal;
}

export function safeText(value: string): string {
  // Only host metadata goes through here; remote byte output remains untouched.
  return value.replace(/[\p{Cc}\p{Cf}]/gu, '\uFFFD').slice(0, 180);
}
