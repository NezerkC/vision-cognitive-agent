import { useState } from 'react';
import { Terminal, Brain, ChevronDown, ChevronUp } from 'lucide-react';
import { useActivityStore } from '../../stores/useActivityStore';

/** The agent's latest real steps. Hidden until there is something to show. */
export default function ActivityOverlay() {
  const [isExpanded, setIsExpanded] = useState(true);
  const entries = useActivityStore((state) => state.entries);
  const isThinking = useActivityStore((state) => state.isThinking);

  if (entries.length === 0 && !isThinking) return null;

  return (
    <div className={`absolute bottom-4 right-4 z-40 bg-[#252526] border border-[#3c3c3c] shadow-lg rounded-md overflow-hidden ${isExpanded ? 'w-80' : 'w-40'}`}>
      <button
        className="w-full flex items-center justify-between bg-[#2d2d2d] px-3 py-2 hover:bg-[#333333]"
        onClick={() => setIsExpanded(!isExpanded)}
        aria-expanded={isExpanded}
      >
        <span className="flex items-center gap-2">
          <Brain size={16} className="text-emerald-500" />
          <span className="text-xs font-semibold text-gray-200">Visión</span>
        </span>
        {isExpanded ? <ChevronDown size={16} className="text-gray-400" /> : <ChevronUp size={16} className="text-gray-400" />}
      </button>

      {isExpanded && (
        <div className="p-3 flex flex-col gap-2">
          {entries.slice(-5).map(({ id, text }) => (
            <div key={id} className="flex gap-2 text-xs text-gray-300">
              <Terminal size={12} className="text-blue-400 mt-0.5 shrink-0" />
              <span className="min-w-0 break-words line-clamp-2">{text}</span>
            </div>
          ))}
          {isThinking && (
            <div className="flex gap-2 text-xs text-emerald-400 animate-pulse mt-1">
              <span className="font-bold">_</span>
              <span>Pensando...</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
