import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { openUrl } from '@tauri-apps/plugin-opener';
import { Download, ExternalLink, Heart, Loader2, Lock, Search } from 'lucide-react';
import { formatMetric } from '../../lib/format';
import {
  analyzeModel,
  contextLabel,
  describeFit,
  fidelityLabel,
  fitsInGpu,
  formatParameters,
  hasNumbers,
  KV_OPTIONS,
  kvRiskText,
  reachLabel,
  searchModels,
  speedText,
  type FoundModel,
  type KvCache,
  type Report,
  type Tone,
} from '../../lib/modelFinder';

const TONES: Record<Tone, string> = {
  good: 'text-[#3fb950]',
  warn: 'text-[#e2c08d]',
  bad: 'text-[#f14c4c]',
  neutral: 'text-[#8a8a8a]',
};
const DEFAULT_CONTEXT = 8192;
const compact = new Intl.NumberFormat('es', { notation: 'compact' });

/** Runs one request at a time: starting another cancels the previous one, so late answers never win. */
function useLatest() {
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  return useCallback(() => {
    controller.current?.abort();
    controller.current = new AbortController();
    return controller.current.signal;
  }, []);
}

const messageOf = (error: unknown) => (error instanceof Error ? error.message : 'Algo falló. Probá de nuevo.');

export default function ModelFinderView() {
  const [query, setQuery] = useState('');
  const [models, setModels] = useState<FoundModel[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState('');
  const [onlyFitting, setOnlyFitting] = useState(false);

  const [selected, setSelected] = useState('');
  const [context, setContext] = useState(DEFAULT_CONTEXT);
  const [kv, setKv] = useState<KvCache>('f16');
  const [report, setReport] = useState<Report | null>(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [reportError, setReportError] = useState('');

  const nextSearch = useLatest();
  const nextAnalysis = useLatest();

  const search = useCallback(async (text: string) => {
    const signal = nextSearch();
    setSearching(true);
    setSearchError('');
    try {
      const { models } = await searchModels(text, signal);
      if (!signal.aborted) setModels(models);
    } catch (error) {
      if (!signal.aborted) setSearchError(messageOf(error));
    } finally {
      if (!signal.aborted) setSearching(false);
    }
  }, [nextSearch]);

  const analyze = useCallback(async (repo: string, tokens: number, cache: KvCache) => {
    const signal = nextAnalysis();
    setSelected(repo);
    setContext(tokens);
    setKv(cache);
    setAnalyzing(true);
    setReportError('');
    setReport((current) => (current?.repo === repo ? current : null));
    try {
      const result = await analyzeModel(repo, tokens, cache, signal);
      if (!signal.aborted) setReport(result);
    } catch (error) {
      if (!signal.aborted) setReportError(messageOf(error));
    } finally {
      if (!signal.aborted) setAnalyzing(false);
    }
  }, [nextAnalysis]);

  useEffect(() => {
    void search('');
  }, [search]);

  const visible = models?.filter((model) => !onlyFitting || fitsInGpu(model));

  const submit = (event: FormEvent) => {
    event.preventDefault();
    void search(query);
  };

  return (
    <div className="h-full flex flex-col bg-[#1e1e1e] text-[#cccccc] text-xs">
      <form onSubmit={submit} className="p-3 border-b border-[#3c3c3c] flex gap-2">
        <div className="relative flex-1">
          <Search size={14} className="absolute left-2.5 top-2.5 text-[#8a8a8a]" aria-hidden />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Buscar modelos en Hugging Face"
            aria-label="Buscar modelos en Hugging Face"
            className="w-full bg-[#3c3c3c] border border-transparent focus:border-[#a78bfa] rounded pl-8 pr-2 py-2 outline-none"
          />
        </div>
        <button type="submit" className="bg-[#7c6ff0] hover:bg-[#8d81f5] text-white rounded px-4 font-medium">
          Buscar
        </button>
      </form>

      <label className="px-3 py-2 border-b border-[#3c3c3c] flex items-center gap-2">
        <input
          type="checkbox"
          checked={onlyFitting}
          onChange={(event) => setOnlyFitting(event.target.checked)}
          className="accent-[#7c6ff0]"
        />
        Solo los que entran en la GPU
      </label>

      <div className="flex-1 min-h-0 flex">
        <div className="w-[38%] min-w-[220px] border-r border-[#3c3c3c] overflow-y-auto" aria-busy={searching}>
          {searchError && <p role="alert" className="p-4 text-[#f14c4c]">{searchError}</p>}
          {!searchError && !models && <Loading text="Buscando modelos" />}
          {visible?.length === 0 && !searching && (
            <p className="p-4 text-[#8a8a8a]">{models?.length ? 'Ninguno de estos entra en tu GPU.' : 'No hay modelos GGUF con ese nombre. Probá con menos palabras.'}</p>
          )}
          <ul className={searching ? 'opacity-50' : ''}>
            {visible?.map((model) => (
              <ModelRow
                key={model.repo}
                model={model}
                active={model.repo === selected}
                onSelect={() => void analyze(model.repo, DEFAULT_CONTEXT, 'f16')}
              />
            ))}
          </ul>
        </div>

        <div className="flex-1 min-w-0 overflow-y-auto" aria-busy={analyzing}>
          {reportError && <p role="alert" className="p-4 text-[#f14c4c]">{reportError}</p>}
          {!selected && (
            <p className="p-6 text-[#8a8a8a] max-w-md leading-relaxed">
              Elegí un modelo para ver qué versiones entran en tu PC y a qué velocidad escribirían.
              No se descarga el modelo: se lee solo el comienzo de cada archivo.
            </p>
          )}
          {analyzing && !report && <Loading text="Leyendo las versiones del modelo. Puede tardar unos segundos" />}
          {report && !reportError && (
            <ReportPanel
              report={report}
              context={context}
              kv={kv}
              busy={analyzing}
              onChange={(tokens, cache) => void analyze(report.repo, tokens, cache)}
            />
          )}
        </div>
      </div>
    </div>
  );
}

function Loading({ text }: { text: string }) {
  return (
    <p className="p-4 text-[#8a8a8a] flex items-center gap-2" role="status">
      <Loader2 size={14} className="animate-spin" aria-hidden /> {text}
    </p>
  );
}

function ModelRow({ model, active, onSelect }: { model: FoundModel; active: boolean; onSelect: () => void }) {
  const [author, name] = model.repo.split('/');
  const reach = reachLabel(model.reach);
  return (
    <li>
      <button
        onClick={onSelect}
        aria-pressed={active}
        className={`w-full text-left px-3 py-2.5 border-b border-[#2d2d2d] ${active ? 'bg-[#37373d]' : 'hover:bg-[#2a2d2e]'}`}
      >
        <span className="flex items-center gap-1.5 text-white font-medium">
          <span className="truncate" title={model.repo}>{name}</span>
          {model.gated && <Lock size={11} className="shrink-0 text-[#e2c08d]" aria-label="Pide permiso" />}
        </span>
        <span className="flex items-center gap-3 mt-1 text-[11px] text-[#8a8a8a]">
          <span className="truncate">{author}</span>
          <span>{formatParameters(model.parameters)}</span>
          <span className="flex items-center gap-1"><Download size={10} aria-label="Descargas" />{compact.format(model.downloads)}</span>
          <span className="flex items-center gap-1"><Heart size={10} aria-label="Me gusta" />{compact.format(model.likes)}</span>
        </span>
        {reach && (
          <span className={`block mt-1 text-[11px] ${TONES[reach.tone]}`}>
            {reach.label}
            {model.max_bits !== null && fitsInGpu(model) && (
              <span className="text-[#8a8a8a]">, hasta {Math.min(16, model.max_bits).toFixed(1)} bits</span>
            )}
          </span>
        )}
      </button>
    </li>
  );
}

interface ReportPanelProps {
  report: Report;
  context: number;
  kv: KvCache;
  busy: boolean;
  onChange: (tokens: number, kv: KvCache) => void;
}

function ReportPanel({ report, context, kv, busy, onChange }: ReportPanelProps) {
  const openPage = () => {
    const url = `https://huggingface.co/${report.repo}`;
    openUrl(url).catch(() => window.open(url, '_blank', 'noopener'));
  };
  const risk = kvRiskText(report.kv_risk);
  const suggestion = report.kv_suggestion;
  const suggestionRisk = suggestion && kvRiskText(suggestion.risk);
  const best = report.quants.find((quant) => quant.label === report.recommended);
  const facts = [
    report.is_moe === null ? null : report.is_moe ? 'MoE' : 'Denso',
    report.license && `Licencia ${report.license}`,
    report.max_context && `Contexto máximo ${contextLabel(report.max_context)}`,
  ].filter(Boolean);

  return (
    <div className="p-4 space-y-4">
      <header className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-white text-sm font-semibold break-words">{report.repo}</h2>
          <p className="mt-1 text-[#8a8a8a]">{facts.join(', ')}</p>
        </div>
        <button onClick={openPage} className="shrink-0 flex items-center gap-1.5 text-[#a78bfa] hover:text-white">
          Ver ficha <ExternalLink size={12} aria-hidden />
        </button>
      </header>

      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <label className="flex items-center gap-2">
          Contexto
          <select
            value={context}
            onChange={(event) => onChange(Number(event.target.value), kv)}
            className="bg-[#3c3c3c] border border-transparent focus:border-[#a78bfa] rounded px-2 py-1 outline-none"
          >
            {report.contexts.map((tokens) => (
              <option key={tokens} value={tokens}>{contextLabel(tokens)}</option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2">
          Caché KV
          <select
            value={kv}
            onChange={(event) => onChange(context, event.target.value as KvCache)}
            className="bg-[#3c3c3c] border border-transparent focus:border-[#a78bfa] rounded px-2 py-1 outline-none"
          >
            {KV_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </select>
        </label>
      </div>

      {best && (
        <p className="bg-[#2c2640] rounded p-3 leading-relaxed">
          Para tu PC: <strong className="text-white font-mono">{best.label}</strong>, unos {speedText(best.fit).value.replace('≈ ', '')}
          {best.largest_gpu_context ? `. Entra en la GPU con hasta ${contextLabel(best.largest_gpu_context)} de contexto` : ''}.
        </p>
      )}
      {!best && report.quants.length > 0 && (
        <p className="text-[#e2c08d]">Ninguna versión entra entera en la GPU con este contexto.</p>
      )}
      {report.table_file && (
        <p className="text-[#e2c08d]">
          Necesita además una tabla de {formatMetric(report.table_file.size_gb, 1, ' GB')}, que ya sumamos a la RAM.
        </p>
      )}
      {risk && <p className={TONES[risk.tone]}>{risk.label}</p>}
      {suggestion && (
        <p className="border border-[#3c3c3c] rounded p-3 leading-relaxed">
          Con la caché KV en 8 bits entraría <strong className="text-white font-mono">{suggestion.label}</strong>, más cercana al original.{' '}
          {suggestionRisk && <span className={TONES[suggestionRisk.tone]}>{suggestionRisk.label}</span>}
        </p>
      )}

      {report.quants.length === 0 ? (
        <p className="text-[#8a8a8a]">Este repositorio no tiene archivos GGUF para analizar.</p>
      ) : (
        <table className={`w-full border-collapse ${busy ? 'opacity-50' : ''}`}>
          <thead className="text-left text-[11px] text-[#8a8a8a]">
            <tr className="border-b border-[#3c3c3c]">
              <th className="font-medium py-1.5 pr-3">Versión</th>
              <th className="font-medium py-1.5 pr-3">Frente al original</th>
              <th className="font-medium py-1.5 pr-3">En tu PC</th>
              <th className="font-medium py-1.5 text-right">Velocidad</th>
            </tr>
          </thead>
          <tbody>
            {report.quants.map((quant) => {
              const fit = describeFit(quant.fit);
              const speed = speedText(quant.fit);
              const numbers = hasNumbers(quant.fit) && quant.fit.placement !== 'none' ? quant.fit : null;
              const fidelity = fidelityLabel(quant.fidelity);
              const recommended = quant.label === report.recommended;
              return (
                <tr key={quant.label} className={`border-b border-[#2d2d2d] align-top ${recommended ? 'bg-[#2c2640]' : ''}`}>
                  <td className="py-2 pr-3 pl-1 font-mono text-white">
                    {quant.label}
                    <span className="block font-sans text-[11px] text-[#8a8a8a]">{formatMetric(quant.size_gb, 1, ' GB')}</span>
                  </td>
                  <td className="py-2 pr-3 whitespace-nowrap">
                    <span className={TONES[fidelity?.tone ?? 'neutral']}>{fidelity?.label ?? '—'}</span>
                    {quant.bits_per_weight && (
                      <span className="block text-[11px] text-[#8a8a8a]">{formatMetric(quant.bits_per_weight, 1, ' bits')}</span>
                    )}
                  </td>
                  <td className="py-2 pr-3">
                    <span className={TONES[fit.tone]}>{fit.label}</span>
                    {numbers && (
                      <span className="block text-[11px] text-[#8a8a8a]">
                        {formatMetric(numbers.vram_gb, 1, ' GB')} de VRAM, {formatMetric(numbers.ram_gb, 1, ' GB')} de RAM
                      </span>
                    )}
                  </td>
                  <td className="py-2 pr-1 text-right tabular-nums whitespace-nowrap">
                    <span className="text-white">{speed.value}</span>
                    {speed.range && <span className="block text-[11px] text-[#8a8a8a]">{speed.range}</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}

      <p className="text-[11px] text-[#8a8a8a] leading-relaxed">
        Son estimaciones para llama.cpp con una sola conversación. La GPU se llena primero y a la RAM va lo que no entra.
        La recomendada es la más cercana al original que entra entera en la GPU. La fidelidad es una guía según los bits, no una
        medición de ese archivo: algunas versiones optimizadas rinden mejor de lo que indica.
      </p>
    </div>
  );
}
