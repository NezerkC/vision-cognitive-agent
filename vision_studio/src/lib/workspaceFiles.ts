import { invoke, isTauri } from '@tauri-apps/api/core';
import { useSettingsStore } from '../stores/useSettingsStore';

export interface CommandResult {
  stdout: string;
  stderr: string;
  exit_code: number;
}

/** Runs a Rust command after registering the open folder; Rust asks the user natively the first time. */
async function inWorkspace<T>(command: string, args: Record<string, unknown>): Promise<T> {
  if (!isTauri()) throw new Error('Esta función solo está disponible en la app de escritorio.');
  await invoke('set_workspace', { path: useSettingsStore.getState().currentWorkspacePath });
  return invoke<T>(command, args);
}

export const readFile = (path: string) => inWorkspace<string>('read_file_content', { path });

export const writeFile = (path: string, content: string) => inWorkspace<string>('write_file_content', { path, content });

/** Rust shows the command in a native dialog and runs it only if the user accepts. */
export const runCommand = (command: string) =>
  inWorkspace<CommandResult>('execute_powershell_command', { command, cwd: null });

/** The message of anything thrown: Tauri commands reject with plain strings. */
export const errorMessage = (error: unknown) => (error instanceof Error ? error.message : String(error));
