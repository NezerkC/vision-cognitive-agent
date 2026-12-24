import { describe, expect, it } from 'vitest';
import { LineBuffer } from './lineBuffer';

const run = (buffer: LineBuffer, command: string) => {
  buffer.type(command);
  return buffer.type('\r');
};

describe('LineBuffer', () => {
  it('returns the command only on Enter', () => {
    const buffer = new LineBuffer();

    expect(buffer.type('git status')).toBeNull();
    expect(buffer.type('\r')).toBe('git status');
    expect(buffer.text).toBe('');
  });

  it('keeps a multi-line paste on one line without running it', () => {
    const buffer = new LineBuffer();

    expect(buffer.type('dir\r\nwhoami\r')).toBeNull();
    expect(buffer.text).toBe('dir whoami ');
  });

  it('deletes whole characters and clears the line', () => {
    const buffer = new LineBuffer();
    buffer.type('añ😀');
    buffer.type('\x7f');
    expect(buffer.text).toBe('añ');
    buffer.type('\x03');
    expect(buffer.text).toBe('');
  });

  it('walks the history and back to an empty line', () => {
    const buffer = new LineBuffer();
    run(buffer, 'one');
    run(buffer, 'two');

    buffer.type('\x1b[A');
    buffer.type('\x1b[A');
    buffer.type('\x1b[A');
    expect(buffer.text).toBe('one');
    buffer.type('\x1b[B');
    expect(buffer.text).toBe('two');
    buffer.type('\x1b[B');
    expect(buffer.text).toBe('');
  });
});
