import { describe, expect, it } from 'vitest';
import { fileBadge, languageName, modelUri, relativeParts } from './filePresentation';

describe('file presentation', () => {
  it('labels files by extension and unknown ones as text', () => {
    expect([fileBadge('main.py').label, languageName('main.py')]).toEqual(['PY', 'Python']);
    expect([languageName('LICENSE'), languageName('App.tsx')]).toEqual(['Texto', 'TypeScript TSX']);
  });

  it('shows the path from the project folder down', () => {
    expect(relativeParts('c:/Dev/ws/src/a.py', 'C:\\Dev\\ws')).toEqual(['ws', 'src', 'a.py']);
    expect(relativeParts('D:/other/a.py', 'C:\\Dev\\ws')).toEqual(['D:', 'other', 'a.py']);
  });

  it('encodes Windows and POSIX paths as file URIs without losing extensions on # or ?', () => {
    expect(modelUri('C:\\ws\\sub carpeta\\script #1 ñ.py')).toBe(
      'file:///C:/ws/sub%20carpeta/script%20%231%20%C3%B1.py',
    );
    expect(modelUri('/tmp/dir/a?b#c.ts')).toBe('file:///tmp/dir/a%3Fb%23c.ts');
  });
});
