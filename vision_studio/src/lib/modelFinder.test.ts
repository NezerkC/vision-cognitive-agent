import { describe, expect, it } from 'vitest';
import { contextLabel, describeFit, fidelityLabel, formatParameters, kvRiskText, reachLabel, speedText, type Fit } from './modelFinder';

const fit = (changes: Partial<Fit> = {}): Fit => ({
  placement: 'gpu',
  vram_gb: 10,
  ram_gb: 2.5,
  gpu_share: 1,
  tokens_per_second: 36.3,
  tokens_per_second_low: 30.9,
  tokens_per_second_high: 41.7,
  confidence: 'high',
  ...changes,
});

describe('speedText', () => {
  it('shows the estimate and its range', () => {
    expect(speedText(fit())).toEqual({ value: '≈ 36 tokens/s', range: 'entre 31 y 42' });
  });

  it('keeps a decimal for slow models, where it matters', () => {
    const slow = fit({ tokens_per_second: 4.26, tokens_per_second_low: 2.3, tokens_per_second_high: 6.2 });
    expect(speedText(slow).value).toBe('≈ 4.3 tokens/s');
  });

  it('says so when the speed is unknown or the model does not fit', () => {
    expect(speedText(fit({ tokens_per_second: null })).value).toBe('Sin dato');
    expect(speedText({ placement: 'none' }).value).toBe('—');
    expect(speedText(null).value).toBe('—');
  });
});

describe('describeFit', () => {
  it('explains where the model runs', () => {
    expect(describeFit(fit()).label).toBe('Entra en la GPU');
    expect(describeFit(fit({ placement: 'mixed', gpu_share: 0.827 })).label).toBe('GPU 83% + RAM');
    expect(describeFit(fit({ placement: 'cpu' })).label).toBe('Solo RAM');
    expect(describeFit({ placement: 'none' }).label).toBe('No entra');
    expect(describeFit(null).label).toBe('Sin datos');
  });
});

describe('fidelity', () => {
  it('warns when a version loses quality', () => {
    expect(fidelityLabel('very_high')).toEqual({ label: 'Muy fiel', tone: 'good' });
    expect(fidelityLabel('low')?.tone).toBe('bad');
    expect(fidelityLabel(undefined)).toBeNull();
  });

  it('is honest about what nobody measured', () => {
    expect(kvRiskText('none')).toBeNull();
    expect(kvRiskText('high')?.tone).toBe('bad');
    expect(kvRiskText('unknown')?.label).toContain('No encontramos mediciones');
  });
});

describe('labels', () => {
  it('formats parameters and contexts', () => {
    expect(formatParameters(27_854_794_240)).toBe('28B');
    expect(formatParameters(1_230_000_000)).toBe('1.2B');
    expect(formatParameters(270_000_000)).toBe('270M');
    expect(formatParameters(null)).toBe('—');
    expect(contextLabel(8192)).toBe('8k');
    expect(contextLabel(1048576)).toBe('1M');
  });

  it('gives no verdict for models of unknown size', () => {
    expect(reachLabel(null)).toBeNull();
    expect(reachLabel('compressed')?.label).toBe('Entra comprimido');
  });
});
