import { useEffect, useRef } from 'react';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import { LineBuffer } from '../../lib/lineBuffer';
import { errorMessage, runCommand } from '../../lib/workspaceFiles';

const PROMPT = '$ ';

/** Runs each line as one PowerShell command in the project folder, after Rust's native confirmation. */
export default function IntegratedTerminal() {
  const terminalRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const container = terminalRef.current;
    if (!container) return;

    const term = new Terminal({
      theme: { background: '#1e1e1e', foreground: '#cccccc', cursor: '#ffffff' },
      fontFamily: 'Consolas, "Cascadia Mono", monospace',
      fontSize: 13,
      cursorBlink: true,
      convertEol: true,
    });
    const fitAddon = new FitAddon();
    term.loadAddon(fitAddon);
    term.open(container);

    const buffer = new LineBuffer();
    let isRunning = false;
    let isDisposed = false;

    const showLine = () => term.write(`\x1b[2K\r${PROMPT}${buffer.text}`);

    const execute = async (command: string) => {
      isRunning = true;
      let output: string;
      try {
        const { stdout, stderr, exit_code } = await runCommand(command);
        const code = exit_code === 0 ? '' : `\x1b[31mCódigo de salida: ${exit_code}\x1b[0m`;
        output = [stdout.trimEnd(), stderr.trimEnd() && `\x1b[31m${stderr.trimEnd()}\x1b[0m`, code].filter(Boolean).join('\n');
      } catch (error) {
        output = `\x1b[31m${errorMessage(error)}\x1b[0m`;
      }
      isRunning = false;
      if (isDisposed) return;
      term.write(`${output ? `${output}\n` : ''}${PROMPT}`);
    };

    term.writeln('\x1b[1;32mVisión OS 2.0\x1b[0m - PowerShell');
    term.writeln('\x1b[90mCada comando pide tu confirmación y se ejecuta en la carpeta del proyecto.\x1b[0m\n');
    term.write(PROMPT);

    const input = term.onData((data) => {
      if (isRunning) return;
      const command = buffer.type(data);
      if (command === null) return showLine();
      term.write('\n');
      if (command) void execute(command);
      else term.write(PROMPT);
    });

    // Follows the panel as well as the window: the panel can be resized on its own.
    const observer = new ResizeObserver(() => fitAddon.fit());
    observer.observe(container);

    return () => {
      isDisposed = true;
      observer.disconnect();
      input.dispose();
      term.dispose();
    };
  }, []);

  return <div className="terminal-output" ref={terminalRef}></div>;
}
