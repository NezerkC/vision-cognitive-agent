/** The line being typed in the terminal, with history. It has no cursor movement: editing happens at the end. */
export class LineBuffer {
  private line = '';
  private history: string[] = [];
  private position = 0;

  get text() {
    return this.line;
  }

  /** Applies typed or pasted data. Returns the command when Enter completes one, else null. */
  type(data: string): string | null {
    if (data === '\x1b[A') this.recall(-1);
    else if (data === '\x1b[B') this.recall(1);
    else if (data === '\x7f') this.line = Array.from(this.line).slice(0, -1).join('');
    else if (data === '\x03') this.reset('');
    else if (data === '\r') return this.submit();
    // A paste stays on one line so it never runs without Enter; other control sequences are ignored.
    else if (!data.startsWith('\x1b')) this.line += data.replace(/[\r\n]+/g, ' ').replace(/[\x00-\x1f\x7f]/g, '');
    return null;
  }

  private submit() {
    const command = this.line.trim();
    if (command && command !== this.history[this.history.length - 1]) this.history.push(command);
    this.reset('');
    return command;
  }

  private recall(step: number) {
    this.position = Math.max(0, Math.min(this.history.length, this.position + step));
    this.line = this.history[this.position] ?? '';
  }

  private reset(line: string) {
    this.line = line;
    this.position = this.history.length;
  }
}
