import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isDirty, useEditorStore } from './useEditorStore';

const disk = new Map<string, string>();

vi.mock('../lib/workspaceFiles', () => ({
  readFile: async (path: string) => {
    const content = disk.get(path);
    if (content === undefined) throw new Error('La ruta no existe');
    return content;
  },
  writeFile: async (path: string, content: string) => void disk.set(path, content),
}));

const store = () => useEditorStore.getState();

describe('useEditorStore', () => {
  beforeEach(() => {
    useEditorStore.setState(useEditorStore.getInitialState(), true);
    disk.clear();
    disk.set('C:\\ws\\a.py', 'a');
    disk.set('C:\\ws\\b.py', 'b');
  });

  it('opens each file once, however its path is written', async () => {
    await Promise.all([store().open('C:\\ws\\a.py'), store().open('C:\\ws\\a.py')]);
    await store().open('C:/ws/a.py');

    expect(store().files).toHaveLength(1);
    expect(store().activePath).toBe('C:\\ws\\a.py');
  });

  it('treats Windows paths with different letter casing as the same file', async () => {
    await store().open('C:\\ws\\a.py');
    await store().open('c:/WS/A.PY');

    expect(store().files).toHaveLength(1);
    expect(store().activePath).toBe('C:\\ws\\a.py');

    store().edit('C:\\ws\\a.py', 'updated');
    expect(await store().save('c:/WS/A.PY')).toBe(true);
    expect(disk.get('C:\\ws\\a.py')).toBe('updated');
    expect(isDirty(store().files[0])).toBe(false);
  });

  it('opens nothing when the file cannot be read', async () => {
    await expect(store().open('C:\\ws\\nope.py')).rejects.toThrow('no existe');
    expect(store().files).toEqual([]);
  });

  it('writes edits to disk and marks the file as saved', async () => {
    await store().open('C:\\ws\\a.py');
    store().edit('C:\\ws\\a.py', 'a2');
    expect(isDirty(store().files[0])).toBe(true);

    expect(await store().save('C:\\ws\\a.py')).toBe(true);

    expect(disk.get('C:\\ws\\a.py')).toBe('a2');
    expect(isDirty(store().files[0])).toBe(false);
  });

  it('does not overwrite a change made outside the editor unless told to', async () => {
    await store().open('C:\\ws\\a.py');
    store().edit('C:\\ws\\a.py', 'mine');
    disk.set('C:\\ws\\a.py', 'agent');

    expect(await store().save('C:\\ws\\a.py')).toBe(false);
    expect(disk.get('C:\\ws\\a.py')).toBe('agent');

    expect(await store().save('C:\\ws\\a.py', true)).toBe(true);
    expect(disk.get('C:\\ws\\a.py')).toBe('mine');
  });

  it('reloads only files without unsaved edits', async () => {
    await store().open('C:\\ws\\a.py');
    await store().open('C:\\ws\\b.py');
    store().edit('C:\\ws\\b.py', 'mine');
    disk.set('C:\\ws\\a.py', 'agent');
    disk.set('C:\\ws\\b.py', 'agent');

    await store().reloadUnedited();

    expect(store().files.map((file) => file.content)).toEqual(['agent', 'mine']);
  });

  it('activates a neighbour when the active file is closed', async () => {
    await store().open('C:\\ws\\a.py');
    await store().open('C:\\ws\\b.py');

    store().close('C:\\ws\\b.py');
    expect(store().activePath).toBe('C:\\ws\\a.py');
    store().close('C:\\ws\\a.py');
    expect(store().activePath).toBeNull();
  });
});
