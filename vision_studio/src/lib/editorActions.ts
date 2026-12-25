import type { editor } from 'monaco-editor';
import { useEditorStore } from '../stores/useEditorStore';
import { useNotificationStore } from '../stores/useNotificationStore';
import { errorMessage } from './workspaceFiles';

const showError = (title: string, error: unknown) =>
  useNotificationStore.getState().addToast({ title, message: errorMessage(error), type: 'error' });

export async function openInEditor(path: string) {
  try {
    await useEditorStore.getState().open(path);
  } catch (error) {
    showError('No se pudo abrir el archivo', error);
  }
}

export async function saveActiveFile() {
  const { activePath, save } = useEditorStore.getState();
  if (!activePath) return;
  try {
    if (await save(activePath)) return;
    if (window.confirm('El archivo cambió en el disco después de abrirlo. ¿Reemplazarlo con tu versión?')) {
      await save(activePath, true);
    }
  } catch (error) {
    showError('No se pudo guardar el archivo', error);
  }
}

let mounted: editor.IStandaloneCodeEditor | null = null;

export const setMountedEditor = (instance: editor.IStandaloneCodeEditor | null) => {
  mounted = instance;
};

/** Undo and redo from the menu bar act on the visible editor. */
export function editHistory(action: 'undo' | 'redo') {
  mounted?.focus();
  mounted?.trigger('menu', action, null);
}
