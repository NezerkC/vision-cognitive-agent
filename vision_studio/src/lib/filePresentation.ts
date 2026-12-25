const BADGES: Record<string, { label: string; color: string }> = {
  py: { label: 'PY', color: '#6cb6ff' },
  js: { label: 'JS', color: '#f0db4f' },
  ts: { label: 'TS', color: '#4fc1ff' },
  tsx: { label: 'TSX', color: '#61dafb' },
  jsx: { label: 'JSX', color: '#61dafb' },
  css: { label: 'CSS', color: '#4fc1ff' },
  html: { label: 'HTM', color: '#f59e6c' },
  json: { label: '{}', color: '#ffb454' },
  yaml: { label: 'YML', color: '#d7a6ff' },
  yml: { label: 'YML', color: '#d7a6ff' },
  rs: { label: 'RS', color: '#e0a98a' },
  md: { label: 'MD', color: '#b0b0b0' },
};

const LANGUAGES: Record<string, string> = {
  py: 'Python', js: 'JavaScript', jsx: 'JavaScript JSX', ts: 'TypeScript', tsx: 'TypeScript TSX', css: 'CSS',
  html: 'HTML', json: 'JSON', yaml: 'YAML', yml: 'YAML', rs: 'Rust', md: 'Markdown', txt: 'Texto',
};

const extension = (name: string) => (name.includes('.') ? name.split('.').pop()!.toLowerCase() : '');

export const fileBadge = (name: string) => BADGES[extension(name)] ?? { label: '·', color: '#b0b0b0' };

export const languageName = (name: string) => LANGUAGES[extension(name)] ?? 'Texto';

/** Path segments from the project folder down, or the whole path for a file outside it. */
export function relativeParts(path: string, workspace: string): string[] {
  const split = (value: string) => value.replace(/\\/g, '/').split('/').filter(Boolean);
  const parts = split(path);
  const root = split(workspace);
  // Windows paths differ in case between the gateway, git and what the user typed.
  const isInside = root.length > 0 && root.every((part, index) => part.toLowerCase() === parts[index]?.toLowerCase());
  return isInside ? parts.slice(root.length - 1) : parts;
}

/** Encodes a filesystem path as a file URI so Monaco keeps the extension even with `#`, `?`, spaces or accents. */
export function modelUri(path: string): string {
  const normalized = path.replace(/\\/g, '/');
  const encoded = normalized
    .split('/')
    .map((segment, index) => (index === 0 && /^[A-Za-z]:$/.test(segment) ? segment : encodeURIComponent(segment)))
    .join('/');
  return encoded.startsWith('/') ? `file://${encoded}` : `file:///${encoded}`;
}
