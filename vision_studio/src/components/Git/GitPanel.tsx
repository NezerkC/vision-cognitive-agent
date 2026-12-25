import { useCallback, useEffect, useState } from 'react';
import { Check, GitBranch, RefreshCw } from 'lucide-react';
import { commitFiles, openWorkspace, readGitStatus, type GitStatus } from '../../lib/gateway';
import { openInEditor } from '../../lib/editorActions';
import { errorMessage } from '../../lib/workspaceFiles';
import { useSettingsStore } from '../../stores/useSettingsStore';

const STATES: Record<string, { label: string; color: string }> = {
  M: { label: 'Modificado', color: 'text-[#e2c08d]' },
  A: { label: 'Añadido', color: 'text-[#73c991]' },
  U: { label: 'Sin seguimiento', color: 'text-[#73c991]' },
  R: { label: 'Renombrado', color: 'text-[#73c991]' },
  D: { label: 'Eliminado', color: 'text-[#f14c4c]' },
  '!': { label: 'En conflicto', color: 'text-[#f14c4c]' },
};

export default function GitPanel() {
  const workspacePath = useSettingsStore((state) => state.currentWorkspacePath);
  const [status, setStatus] = useState<GitStatus | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [message, setMessage] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [isBusy, setIsBusy] = useState(false);

  // New files start unselected, so nothing untracked is committed by accident.
  const show = useCallback((next: GitStatus) => {
    setStatus(next);
    setSelected(new Set(next.changes.filter((c) => c.state !== 'U' && c.state !== '!').map((c) => c.path)));
  }, []);

  const refresh = useCallback(async () => {
    setIsBusy(true);
    setError(null);
    try {
      await openWorkspace(workspacePath);
      show(await readGitStatus());
    } catch (err) {
      setStatus(null);
      setError(errorMessage(err));
    } finally {
      setIsBusy(false);
    }
  }, [workspacePath, show]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const canCommit = !isBusy && selected.size > 0 && message.trim() !== '';

  const handleCommit = async () => {
    if (!canCommit) return;
    setIsBusy(true);
    setError(null);
    try {
      show(await commitFiles([...selected], message));
      setMessage('');
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setIsBusy(false);
    }
  };

  const toggle = (path: string) =>
    setSelected((current) => {
      const next = new Set(current);
      if (!next.delete(path)) next.add(path);
      return next;
    });

  return (
    <div className="p-2 space-y-3 text-xs">
      <div className="flex items-center justify-between gap-2 text-[#8a8a8a]">
        <span className="flex items-center gap-1.5 min-w-0">
          <GitBranch size={13} className="shrink-0" />
          <span className="truncate" title={status?.branch ?? undefined}>{status?.branch ?? 'Sin repositorio'}</span>
        </span>
        <button onClick={() => void refresh()} disabled={isBusy} className="p-1 hover:text-white" title="Actualizar cambios" aria-label="Actualizar cambios">
          <RefreshCw size={12} className={isBusy ? 'animate-spin' : ''} />
        </button>
      </div>

      {error && <p role="alert" className="text-red-400 whitespace-pre-wrap break-words">{error}</p>}
      {status && !status.is_repository && <p className="text-[#8a8a8a]">La carpeta abierta no es un repositorio de git.</p>}

      {status?.is_repository && (
        <>
          <div className="text-[#8a8a8a]">Cambios ({status.changes.length})</div>
          <div className="max-h-[50vh] overflow-y-auto no-scrollbar">
            {status.changes.map((change) => {
              const state = STATES[change.state] ?? { label: change.state, color: 'text-[#cccccc]' };
              return (
                <div key={change.path} className="flex items-center gap-2 rounded px-1 hover:bg-[#2a2d2e]">
                  <input
                    type="checkbox"
                    className="accent-[#0e639c] shrink-0"
                    checked={selected.has(change.path)}
                    disabled={change.state === '!'}
                    onChange={() => toggle(change.path)}
                    aria-label={`Incluir ${change.path}`}
                  />
                  <button
                    className="flex-1 min-w-0 py-1 text-left text-[#cccccc] enabled:hover:text-white"
                    disabled={change.state === 'D'}
                    onClick={() => void openInEditor(`${status.root}/${change.path}`)}
                    title={change.path}
                  >
                    <span className="block truncate">{change.path.split('/').pop()}</span>
                  </button>
                  <span className={`shrink-0 ${state.color}`} title={state.label}>{change.state}</span>
                </div>
              );
            })}
          </div>
          <textarea
            value={message}
            onChange={(event) => setMessage(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) void handleCommit();
            }}
            placeholder="Mensaje de confirmación (Ctrl+Enter)"
            aria-label="Mensaje de confirmación"
            className="w-full bg-[#3c3c3c] border border-transparent focus:border-[#a78bfa] rounded text-[#cccccc] p-2 outline-none resize-none h-20"
          />
          <button
            onClick={() => void handleCommit()}
            disabled={!canCommit}
            className="w-full bg-[#0e639c] enabled:hover:bg-[#1177bb] disabled:opacity-40 text-white rounded py-1.5 flex items-center justify-center gap-1"
          >
            <Check size={14} /> Confirmar (Commit)
          </button>
        </>
      )}
    </div>
  );
}
