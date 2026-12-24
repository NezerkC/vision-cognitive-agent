const API = 'http://127.0.0.1:8000/api';

/** Calls the local gateway and returns its JSON, or throws an error with a message to show. */
export async function gatewayRequest<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API}${path}`, init);
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') throw error;
    throw new Error('Sin conexión con el backend.');
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new Error(body?.detail ?? `El backend respondió con un error (${response.status}).`);
  return body as T;
}

const post = (body: unknown): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
});

/** Makes a folder the gateway's active workspace: the tree, file search and git only act inside it. */
export const openWorkspace = <T = unknown>(path: string) => gatewayRequest<T>('/workspace/open', post({ path }));

export interface FileMatch {
  nombre: string;
  ruta: string;
  ruta_relativa: string;
}

export const searchFiles = (query: string, signal: AbortSignal) =>
  gatewayRequest<FileMatch[]>(`/archivos?q=${encodeURIComponent(query)}`, { signal });

/** M modified, A added, D deleted, R renamed, U untracked, ! in conflict, as sentidos/git_local.py reports them. */
export interface GitChange {
  path: string;
  original_path: string | null;
  state: string;
}

export interface GitStatus {
  is_repository: boolean;
  root: string | null;
  branch: string | null;
  changes: GitChange[];
}

export const readGitStatus = () => gatewayRequest<GitStatus>('/workspace/git');

export const commitFiles = (files: string[], message: string) =>
  gatewayRequest<GitStatus>('/workspace/git/commit', post({ files, message }));
