import { describe, expect, it } from 'vitest';
import { SIDEBAR_TABS, TAB_TITLES, resolveTab } from './navigation';

describe('resolveTab', () => {
  it('keeps every available section', () => {
    for (const tab of SIDEBAR_TABS) expect(resolveTab(tab)).toBe(tab);
  });

  it('falls back to the explorer for sections stored by older builds', () => {
    for (const removed of ['extensions', 'agents', '']) expect(resolveTab(removed)).toBe('explorer');
  });

  it('has a title for every section', () => {
    expect(Object.keys(TAB_TITLES).sort()).toEqual([...SIDEBAR_TABS].sort());
  });
});
