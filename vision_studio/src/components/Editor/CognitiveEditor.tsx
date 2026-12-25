import { useEffect } from 'react';
import Editor from '@monaco-editor/react';
import { Save } from 'lucide-react';
import './monacoSetup';
import ActivityOverlay from './ActivityOverlay';
import { isDirty, useEditorStore, type OpenFile } from '../../stores/useEditorStore';
import { useSettingsStore } from '../../stores/useSettingsStore';
import { saveActiveFile, setMountedEditor } from '../../lib/editorActions';
import { fileBadge, modelUri, relativeParts } from '../../lib/filePresentation';

function Tab({ file, isActive }: { file: OpenFile; isActive: boolean }) {
  const activate = useEditorStore((state) => state.activate);
  const close = useEditorStore((state) => state.close);
  const badge = fileBadge(file.name);
  const dirty = isDirty(file);

  const handleClose = () => {
    if (dirty && !window.confirm(`${file.name} tiene cambios sin guardar. ¿Cerrarlo de todos modos?`)) return;
    close(file.path);
  };

  return (
    <div className={`tab ${isActive ? 'active' : ''}`} title={file.path}>
      <button className="flex items-center gap-2 h-full" onClick={() => activate(file.path)}>
        <span className="file-badge" style={{ background: badge.color }}>{badge.label}</span>
        <span className="tab-name">{file.name}</span>
      </button>
      <button className="tab-close" onClick={handleClose} aria-label={`Cerrar ${file.name}`}>
        {dirty ? '●' : '✕'}
      </button>
    </div>
  );
}

export default function CognitiveEditor() {
  const files = useEditorStore((state) => state.files);
  const activePath = useEditorStore((state) => state.activePath);
  const edit = useEditorStore((state) => state.edit);
  const setCursor = useEditorStore((state) => state.setCursor);
  const workspacePath = useSettingsStore((state) => state.currentWorkspacePath);
  const active = files.find((file) => file.path === activePath);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        void saveActiveFile();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      setMountedEditor(null);
    };
  }, []);

  return (
    <div className="w-full h-full flex flex-col bg-[#1e1e1e] overflow-hidden relative">
      {active && (
        <>
          <div className="tabs flex justify-between">
            <div className="flex min-w-0 overflow-x-auto no-scrollbar">
              {files.map((file) => (
                <Tab key={file.path} file={file} isActive={file === active} />
              ))}
            </div>
            <button
              onClick={() => void saveActiveFile()}
              disabled={!isDirty(active)}
              className="px-4 text-[#8a8a8a] enabled:hover:text-[#cccccc] disabled:opacity-40 transition-colors"
              title="Guardar (Ctrl+S)"
              aria-label="Guardar"
            >
              <Save size={14} />
            </button>
          </div>
          <div className="breadcrumb truncate">
            {relativeParts(active.path, workspacePath).map((part, index) => (
              <span key={index}>
                {index > 0 && <span className="crumb-sep">›</span>}
                {part}
              </span>
            ))}
          </div>
        </>
      )}

      <div className="flex-grow relative min-h-0">
        {active ? (
          <Editor
            height="100%"
            theme="vs-dark"
            path={modelUri(active.path)}
            defaultValue={active.content}
            value={active.content}
            loading="Abriendo editor..."
            onChange={(value) => edit(active.path, value ?? '')}
            onMount={(instance) => {
              setMountedEditor(instance);
              instance.onDidChangeCursorPosition(({ position }) => setCursor(position.lineNumber, position.column));
            }}
            options={{
              minimap: { enabled: false },
              fontSize: 14,
              wordWrap: 'on',
              lineNumbersMinChars: 3,
              padding: { top: 16 },
              scrollBeyondLastLine: false,
              smoothScrolling: true,
            }}
          />
        ) : (
          <div className="editor-placeholder h-full">
            <div className="hint">Elige un archivo en el Explorador para abrirlo.</div>
          </div>
        )}
        <ActivityOverlay />
      </div>
    </div>
  );
}
