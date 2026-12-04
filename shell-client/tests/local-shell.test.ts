import { describe, expect, it, vi } from 'vitest';
import { LocalShell } from '../src/local-shell';
import { MshPrompt, TerminalRouter } from '../src/terminal-router';

const settle = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };

describe('local terminal', () => {
  it('starts offline, edits a command and completes its subcommand', async () => {
    const write = vi.fn(), run = vi.fn();
    const shell = new LocalShell(write, vi.fn(), { 'key list': { usage: 'key list', description: 'List keys', run } });
    shell.activate();
    expect(write).toHaveBeenCalledWith('local /> ');
    shell.input('ky'); shell.input('\x1b[D'); shell.input('e'); shell.input('\x1b[C'); shell.input(' l\t\r');
    expect(run).toHaveBeenCalledExactlyOnceWith([]);
    await settle();
    shell.input('help key\r');
    expect(write.mock.calls.flat().join('')).toContain('key list — List keys');
  });

  it('recalls command names without secret-like arguments and does not execute past one pasted line', async () => {
    const write = vi.fn(), run = vi.fn();
    const shell = new LocalShell(write, vi.fn(), { 'key import': { usage: 'key import [name]', description: '', run } });
    shell.activate();
    shell.input('key import target\rkey import second\r');
    expect(run).toHaveBeenCalledExactlyOnceWith(['target']);
    await settle();
    write.mockClear();
    shell.input('\x1b[A');
    expect(write.mock.calls.flat().join('')).not.toContain('target');
  });

  it('accepts local commands immediately after cancelling a pending connection', async () => {
    const write = vi.fn(), status = vi.fn();
    let rejectConnect!: (error: Error) => void;
    const shell = new LocalShell(write, vi.fn(), {
      'connect ble': { usage: 'connect ble', description: '', run: () => {
        router.connecting();
        return new Promise<void>((_, reject) => { rejectConnect = reject; });
      } },
      status: { usage: 'status', description: '', run: status },
    });
    const router = new TerminalRouter(shell);
    router.returnLocal();
    router.input('connect ble\r');
    router.returnLocal();
    expect(write).toHaveBeenLastCalledWith('local /> ');
    router.input('status\r');
    expect(status).toHaveBeenCalledExactlyOnceWith([]);
    await settle();
    write.mockClear();
    rejectConnect(new Error('old picker cancelled'));
    await settle();
    expect(write).not.toHaveBeenCalled();
  });
});

describe('single-terminal routing', () => {
  it('finds a split prompt and blocks BLE input until ready; local escape stays local', async () => {
    const local = { activate: vi.fn(), deactivate: vi.fn(), input: vi.fn() };
    const router = new TerminalRouter(local);
    const remote = { send: vi.fn().mockResolvedValue(undefined), close: vi.fn(), fail: vi.fn() };
    const prompt = new MshPrompt(), encode = (s: string) => new TextEncoder().encode(s);
    router.input('help');
    expect(local.input).toHaveBeenCalledExactlyOnceWith('help');
    router.connecting(); router.attach(remote, false);
    router.input('version');
    expect(prompt.observe(encode('\x1b[1mmsh '))).toBe(false);
    expect(prompt.observe(encode('>'))).toBe(true);
    router.enable(remote); router.input('\x03'); router.input('\t');
    await settle();
    expect(remote.send.mock.calls.map(([data]) => [...data])).toEqual([[3], [9]]);
    router.input('ignored\x1d');
    expect(remote.close).toHaveBeenCalledTimes(1);
    router.returnLocal(); router.input('status');
    expect(local.input).toHaveBeenLastCalledWith('status');
  });

  it('does not route queued bytes or old failures to a replacement session', async () => {
    const local = { activate: vi.fn(), deactivate: vi.fn(), input: vi.fn() };
    const router = new TerminalRouter(local);
    let reject!: (error: Error) => void;
    const old = { send: vi.fn().mockImplementation(() => new Promise((_, no) => { reject = no; })), close: vi.fn(), fail: vi.fn() };
    const replacement = { send: vi.fn().mockResolvedValue(undefined), close: vi.fn(), fail: vi.fn() };
    router.attach(old, true); router.input('a'); router.input('b'); await settle();
    router.returnLocal(); router.attach(replacement, true); router.input('c');
    reject(new Error('old link gone')); await settle();
    expect(old.send).toHaveBeenCalledTimes(1);
    expect(old.fail).not.toHaveBeenCalled();
    expect(replacement.send).toHaveBeenCalledExactlyOnceWith(new Uint8Array([99]));
  });
});
