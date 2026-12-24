/** Types and texts of the model finder. The estimates come from the backend (core/domain/model_fit.py). */

const API = 'http://127.0.0.1:8000/api';

export type Tone = 'good' | 'warn' | 'bad' | 'neutral';
export type Reach = 'gpu' | 'compressed' | 'mixed' | 'none';
export type Fidelity = 'identical' | 'very_high' | 'high' | 'medium' | 'low';
export type KvCache = 'f16' | 'q8_0' | 'q4_0';
export type KvRisk = 'none' | 'low' | 'medium' | 'high' | 'unknown';

export interface Hardware {
  gpu_name: string | null;
  vram_total_gb: number | null;
  vram_free_gb: number | null;
  vram_bandwidth_gbs: number | null;
  ram_total_gb: number | null;
  ram_free_gb: number | null;
  ram_bandwidth_gbs: number | null;
}

export interface FoundModel {
  repo: string;
  downloads: number;
  likes: number;
  gated: boolean;
  parameters: number | null;
  reach: Reach | null;
  /** Least compressed version that would fit in VRAM. */
  max_bits: number | null;
}

export interface Fit {
  placement: 'gpu' | 'mixed' | 'cpu' | 'none';
  vram_gb: number;
  ram_gb: number;
  gpu_share: number;
  tokens_per_second: number | null;
  tokens_per_second_low: number | null;
  tokens_per_second_high: number | null;
  confidence: 'high' | 'medium' | 'low';
}

/** Models larger than all the memory are discarded by size alone, without the other numbers. */
export type QuantFit = Fit | { placement: 'none' } | null;

export interface Quant {
  label: string;
  size_gb: number;
  fit: QuantFit;
  largest_gpu_context?: number | null;
  bits_per_weight?: number | null;
  fidelity?: Fidelity | null;
}

export interface Report {
  repo: string;
  license: string | null;
  gated: boolean;
  is_moe: boolean | null;
  max_context: number | null;
  contexts: number[];
  quants: Quant[];
  recommended: string | null;
  /** Extra file that every version needs, when the model keeps its lookup table apart. */
  table_file: { label: string; size_gb: number } | null;
  kv_risk: KvRisk;
  kv_suggestion: { kv_cache: KvCache; label: string; risk: KvRisk } | null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API}${path}`, init);
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error;
    throw new Error('No hay conexión con el backend de Vision OS.');
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new Error(body?.message ?? `El backend respondió con un error (${response.status}).`);
  return body as T;
}

export const readHardware = () => request<{ hardware: Hardware; has_token: boolean }>('/modelos/hardware');

export const searchModels = (query: string, signal: AbortSignal) =>
  request<{ models: FoundModel[] }>(`/modelos/huggingface/buscar?${new URLSearchParams({ q: query })}`, { signal });

export const analyzeModel = (repo: string, context: number, kv: KvCache, signal: AbortSignal) =>
  request<Report>(
    `/modelos/huggingface/analizar?${new URLSearchParams({ repo, contexto: String(context), kv })}`,
    { signal },
  );

export const saveToken = (token: string) =>
  request('/config/credenciales', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ clave: 'HF_TOKEN', valor: token }),
  });

export function hasNumbers(fit: QuantFit | undefined): fit is Fit {
  return !!fit && 'vram_gb' in fit;
}

const speed = (value: number) => value.toFixed(value < 10 ? 1 : 0);

export function speedText(fit: QuantFit): { value: string; range?: string } {
  if (!hasNumbers(fit) || fit.placement === 'none') return { value: '—' };
  if (fit.tokens_per_second === null) return { value: 'Sin dato' };
  return {
    value: `≈ ${speed(fit.tokens_per_second)} tokens/s`,
    range: `entre ${speed(fit.tokens_per_second_low ?? 0)} y ${speed(fit.tokens_per_second_high ?? 0)}`,
  };
}

export function describeFit(fit: QuantFit): { label: string; tone: Tone } {
  if (!fit) return { label: 'Sin datos', tone: 'neutral' };
  if (fit.placement === 'gpu') return { label: 'Entra en la GPU', tone: 'good' };
  if (fit.placement === 'none') return { label: 'No entra', tone: 'bad' };
  if (fit.placement === 'cpu') return { label: 'Solo RAM', tone: 'warn' };
  return { label: `GPU ${Math.round(fit.gpu_share * 100)}% + RAM`, tone: 'warn' };
}

const REACH: Record<Reach, { label: string; tone: Tone }> = {
  gpu: { label: 'Entra en la GPU', tone: 'good' },
  compressed: { label: 'Entra comprimido', tone: 'good' },
  mixed: { label: 'GPU + RAM', tone: 'warn' },
  none: { label: 'No entra', tone: 'bad' },
};

const FIDELITY: Record<Fidelity, { label: string; tone: Tone }> = {
  identical: { label: 'Casi idéntica', tone: 'good' },
  very_high: { label: 'Muy fiel', tone: 'good' },
  high: { label: 'Fiel', tone: 'good' },
  medium: { label: 'Pierde algo', tone: 'warn' },
  low: { label: 'Pierde bastante', tone: 'bad' },
};

export const fidelityLabel = (fidelity: Fidelity | null | undefined) => (fidelity ? FIDELITY[fidelity] : null);

export const KV_OPTIONS: { value: KvCache; label: string }[] = [
  { value: 'f16', label: '16 bits (original)' },
  { value: 'q8_0', label: '8 bits' },
  { value: 'q4_0', label: '4 bits' },
];

/** What compressing the KV cache costs for this model, or null when it is not compressed. */
export function kvRiskText(risk: KvRisk): { label: string; tone: Tone } | null {
  switch (risk) {
    case 'none': return null;
    case 'low': return { label: 'Esta familia casi no pierde calidad con esa caché.', tone: 'good' };
    case 'medium': return { label: 'Esta familia pierde algo de calidad con esa caché, sobre todo en documentos largos.', tone: 'warn' };
    case 'high': return { label: 'Esta familia pierde bastante calidad con la caché comprimida. Conviene dejarla en 16 bits.', tone: 'bad' };
    case 'unknown': return { label: 'No encontramos mediciones de esta familia con la caché comprimida.', tone: 'neutral' };
  }
}

export const fitsInGpu = (model: FoundModel) => model.reach === 'gpu' || model.reach === 'compressed';

export const reachLabel = (reach: Reach | null) => (reach ? REACH[reach] : null);

export function formatParameters(count: number | null): string {
  if (!count) return '—';
  if (count < 1e9) return `${Math.round(count / 1e6)}M`;
  return `${(count / 1e9).toFixed(count < 1e10 ? 1 : 0)}B`;
}

export const contextLabel = (tokens: number) =>
  tokens >= 1048576 ? `${Math.round(tokens / 1048576)}M` : `${Math.round(tokens / 1024)}k`;
