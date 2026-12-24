/** A hardware reading for display, or a dash when the gateway reported none (no GPU, no sensor, not connected). */
export function formatMetric(value: number | null | undefined, digits = 1, suffix = ''): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—';
  return `${value.toFixed(digits)}${suffix}`;
}

const AFFECTIVE_STATES: Record<string, string> = {
  calm: 'en calma',
  strained: 'exigido',
  stressed: 'estresado',
  exhausted: 'agotado',
};

/** The backend's affective state in Spanish, or a dash when it reported none. */
export function formatAffectiveState(state: string | null | undefined): string {
  if (!state) return '—';
  return AFFECTIVE_STATES[state] ?? state;
}
