const PROMPT = 'local /> ';
const MAX_LINE = 160;
const MAX_HISTORY = 50;

export interface LocalCommand {
  usage: string;
  description: string;
  run(args: string[]): void | Promise<void>;
}

export class LocalShell {
  private line = '';
  private cursor = 0;
  private history: string[] = [];
  private position = 0;
  private draft = '';
  private escape = '';
  private active = false;
  private running?: symbol;
  private discardLf = false;
  private lineOverflow = false;

  constructor(private readonly write: (value: string) => void,
              private readonly reset: () => void,
              private readonly commands: Readonly<Record<string, LocalCommand>>) {}

  activate(): void {
    this.active = true;
    this.line = this.draft = this.escape = '';
    this.position = this.history.length;
    this.cursor = 0;
    this.lineOverflow = false;
    this.discardLf = false;
    if (!this.running) this.write(PROMPT);
  }

  deactivate(): void {
    this.active = false;
    // A remote opening can outlive the return to Local Shell.
    this.running = undefined;
  }

  private entries(): [string, LocalCommand][] {
    return [
      ['help', { usage: 'help [command]', description: 'Show commands or detailed usage', run: (args) => this.help(args.join(' ')) }],
      ['clear', { usage: 'clear', description: 'Clear the terminal', run: (args) => { if (args.length) throw new Error('Usage: clear'); this.reset(); } }],
      ...Object.entries(this.commands),
    ];
  }

  private help(prefix: string): void {
    const entries = this.entries().filter(([name]) => !prefix || name === prefix || name.startsWith(`${prefix} `));
    this.write(entries.length ? entries.map(([, cmd]) => `${cmd.usage} — ${cmd.description}\r\n`).join('') : 'Unknown help topic.\r\n');
  }

  private repaint(): void {
    const back = this.line.length - this.cursor;
    this.write(`\r\x1b[2K${PROMPT}${this.line}${back ? `\x1b[${back}D` : ''}`);
  }

  private edit(code: string): void {
    if (code === '\x1b[A' || code === '\x1b[B') {
      if (this.position === this.history.length) this.draft = this.line;
      this.position = Math.max(0, Math.min(this.history.length, this.position + (code === '\x1b[A' ? -1 : 1)));
      this.line = this.history[this.position] ?? this.draft;
      this.cursor = this.line.length;
    } else if (code === '\x1b[D') this.cursor = Math.max(0, this.cursor - 1);
    else if (code === '\x1b[C') this.cursor = Math.min(this.line.length, this.cursor + 1);
    else if (code === '\x1b[H' || code === '\x1bOH' || code === '\x01') this.cursor = 0;
    else if (code === '\x1b[F' || code === '\x1bOF' || code === '\x05') this.cursor = this.line.length;
    else if (code === '\x1b[3~') this.line = this.line.slice(0, this.cursor) + this.line.slice(this.cursor + 1);
    this.repaint();
  }

  private complete(): void {
    if (this.cursor !== this.line.length) return;
    const prefix = this.line.trimStart().replace(/ +/g, ' ');
    const names = this.entries().map(([name]) => name).filter((name) => name.startsWith(prefix));
    if (names.length === 1) {
      this.line = `${names[0]} `;
      this.cursor = this.line.length;
    } else if (names.length) this.write(`\r\n${names.join('   ')}\r\n`);
    this.repaint();
  }

  private submit(): void {
    const words = this.line.trim().split(/ +/).filter(Boolean);
    const matched = this.entries().sort(([a], [b]) => b.length - a.length).find(([name]) => {
      const parts = name.split(' ');
      return parts.every((part, i) => words[i] === part);
    });
    const overflow = this.lineOverflow;
    this.line = this.draft = '';
    this.lineOverflow = false;
    this.cursor = 0;
    this.write('\r\n');
    if (overflow || words.length === 0 || !matched) {
      if (overflow) this.write('Command too long.\r\n');
      else if (words.length) this.write('Unknown command. Type help.\r\n');
      this.write(PROMPT);
      return;
    }
    const [name, command] = matched;
    const args = words.slice(name.split(' ').length);
    // Never retain command arguments; secret entry happens only in the modal.
    if (this.history.at(-1) !== name) this.history = [...this.history, name].slice(-MAX_HISTORY);
    this.position = this.history.length;
    const invocation = Symbol();
    this.running = invocation;
    let result: void | Promise<void>;
    // Invoke before yielding so the browser can show its device chooser.
    try { result = command.run(args); }
    catch { this.write(`Could not run command. Usage: ${command.usage}\r\n`); result = undefined; }
    void Promise.resolve(result).catch(() => {
      if (this.running === invocation) this.write('Command failed.\r\n');
    }).finally(() => {
      if (this.running !== invocation) return;
      this.running = undefined;
      if (this.active) this.write(PROMPT);
    });
  }

  input(value: string): void {
    if (!this.active || this.running) return;
    for (const char of value) {
      if (!this.active || this.running) break;
      if (this.discardLf) { this.discardLf = false; if (char === '\n') continue; }
      if (this.escape === '\x1b' && char !== '[' && char !== 'O') this.escape = '';
      if (this.escape) {
        this.escape += char;
        if (this.escape === '\x1b[' || this.escape === '\x1bO' || /^\x1b\[[0-9;]{1,8}$/.test(this.escape)) continue;
        const sequence = this.escape;
        this.escape = '';
        this.edit(sequence);
      } else if (char === '\x1b') this.escape = char;
      else if (char === '\r' || char === '\n') { this.discardLf = char === '\r'; this.submit(); break; }
      else if (char === '\x03') { this.line = ''; this.cursor = 0; this.lineOverflow = false; this.write('^C\r\n' + PROMPT); }
      else if (char === '\t') this.complete();
      else if (char === '\x7f' || char === '\b') {
        if (this.cursor) this.line = this.line.slice(0, --this.cursor) + this.line.slice(this.cursor + 1);
        this.repaint();
      } else if (char === '\x01' || char === '\x05') this.edit(char);
      else if (/^[ -~]$/.test(char)) {
        if (this.line.length < MAX_LINE) {
          this.line = this.line.slice(0, this.cursor) + char + this.line.slice(this.cursor);
          this.cursor++;
          this.repaint();
        } else this.lineOverflow = true;
      }
    }
  }
}
