import { create } from 'zustand';
import { readFile, writeFile } from '../lib/workspaceFiles';

export interface OpenFile {
  path: string;
  name: string;
  content: string;
  /** Content last read from or written to disk; the file is unsaved while `content` differs. */
  saved: string;
}

export const isDirty = (file: OpenFile) => file.content !== file.saved;

export const fileName = (path: string) => path.split(/[/\\]/).pop() || path;

/** One key per file: the gateway, git and user input differ in separators and drive/path casing on Windows. */
const normalizePath = (path: string) => {
  const slashes = path.replace(/\\/g, '/');
  return /^[A-Za-z]:\//.test(slashes) ? slashes.toLowerCase() : slashes;
};
const samePath = (a: string, b: string) => normalizePath(a) === normalizePath(b);

interface EditorState {
  files: OpenFile[];
  activePath: string | null;
  cursor: { line: number; column: number };
  open: (path: string) => Promise<void>;
  activate: (path: string) => void;
  close: (path: string) => void;
  edit: (path: string, content: string) => void;
  setCursor: (line: number, column: number) => void;
  /** Saves the file. Returns false without writing when something else changed it on disk, unless `overwrite`. */
  save: (path: string, overwrite?: boolean) => Promise<boolean>;
  /** Re-reads files without unsaved edits, after the agent may have written to them. */
  reloadUnedited: () => Promise<void>;
}

export const useEditorStore = create<EditorState>()((set, get) => {
  const update = (path: string, change: (file: OpenFile) => OpenFile) =>
    set((state) => ({ files: state.files.map((file) => (file.path === path ? change(file) : file)) }));
  const find = (path: string) => get().files.find((file) => samePath(file.path, path));

  return {
    files: [],
    activePath: null,
    cursor: { line: 1, column: 1 },

    open: async (path) => {
      if (!find(path)) {
        const content = await readFile(path);
        // Two quick clicks read the file twice; only the first answer adds it.
        if (!find(path)) {
          set((state) => ({ files: [...state.files, { path, name: fileName(path), content, saved: content }] }));
        }
      }
      get().activate(find(path)?.path ?? path);
    },

    activate: (path) => set({ activePath: path, cursor: { line: 1, column: 1 } }),

    close: (path) =>
      set((state) => {
        const index = state.files.findIndex((file) => file.path === path);
        const files = state.files.filter((file) => file.path !== path);
        if (state.activePath !== path) return { files };
        return { files, activePath: files[Math.min(index, files.length - 1)]?.path ?? null };
      }),

    edit: (path, content) => update(path, (file) => ({ ...file, content })),

    setCursor: (line, column) => set({ cursor: { line, column } }),

    save: async (path, overwrite = false) => {
      const file = find(path);
      if (!file) return true;
      if (!overwrite) {
        const onDisk = await readFile(file.path).catch(() => null);
        if (onDisk !== null && onDisk !== file.saved) return false;
      }
      await writeFile(file.path, file.content);
      // Edits made while writing stay unsaved.
      update(file.path, (current) => ({ ...current, saved: file.content }));
      return true;
    },

    reloadUnedited: async () => {
      for (const { path } of get().files.filter((file) => !isDirty(file))) {
        const content = await readFile(path).catch(() => null);
        if (content !== null) update(path, (file) => (isDirty(file) ? file : { ...file, content, saved: content }));
      }
    },
  };
});
