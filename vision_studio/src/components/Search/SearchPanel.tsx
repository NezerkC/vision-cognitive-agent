import { useEffect, useState } from 'react';
import { Search } from 'lucide-react';
import { openWorkspace, searchFiles, type FileMatch } from '../../lib/gateway';
import { openInEditor } from '../../lib/editorActions';
import { errorMessage } from '../../lib/workspaceFiles';
import { useSettingsStore } from '../../stores/useSettingsStore';

export default function SearchPanel() {
  const workspacePath = useSettingsStore((state) => state.currentWorkspacePath);
  const [query, setQuery] = useState('');
  const [matches, setMatches] = useState<FileMatch[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setError(null);
    if (!query.trim()) {
      setMatches(null);
      return;
    }
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        await openWorkspace(workspacePath);
        const found = await searchFiles(query, controller.signal);
        if (!controller.signal.aborted) setMatches(found);
      } catch (err) {
        if (controller.signal.aborted) return;
        setMatches(null);
        setError(errorMessage(err));
      }
    }, 250);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [query, workspacePath]);

  return (
    <div className="p-2 space-y-3 text-xs">
      <div className="relative">
        <input
          type="text"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Buscar archivos por nombre"
          aria-label="Buscar archivos por nombre"
          className="w-full bg-[#3c3c3c] border border-transparent focus:border-[#a78bfa] rounded text-[#cccccc] px-2 py-1.5 pl-7 outline-none"
        />
        <Search size={14} className="absolute left-2 top-2 text-[#8a8a8a]" />
      </div>
      {error && <p role="alert" className="text-red-400 break-words">{error}</p>}
      {matches?.length === 0 && <p className="text-[#8a8a8a]">Ningún archivo coincide.</p>}
      {matches?.map((match) => (
        <button
          key={match.ruta}
          onClick={() => void openInEditor(match.ruta)}
          title={match.ruta_relativa}
          className="block w-full text-left px-1 py-1 rounded hover:bg-[#2a2d2e]"
        >
          <span className="block truncate text-[#cccccc]">{match.nombre}</span>
          <span className="block truncate text-[11px] text-[#8a8a8a]">{match.ruta_relativa}</span>
        </button>
      ))}
    </div>
  );
}
