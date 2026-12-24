import { describe, expect, it } from 'vitest';
import { fileBadge, languageName, relativeParts } from './filePresentation';

describe('file presentation', () => {
  it('labels files by extension and unknown ones as text', () => {
    expect([fileBadge('main.py').label, languageName('main.py')]).toEqual(['PY', 'Python']);
    expect([languageName('LICENSE'), languageName('App.tsx')]).toEqual(['Texto', 'TypeScript TSX']);
  });

  it('shows the path from the project folder down', () => {
    expect(relativeParts('c:/Dev/ws/src/a.py', 'C:\\Dev\\ws')).toEqual(['ws', 'src', 'a.py']);
    expect(relativeParts('D:/other/a.py', 'C:\\Dev\\ws')).toEqual(['D:', 'other', 'a.py']);
  });
});
