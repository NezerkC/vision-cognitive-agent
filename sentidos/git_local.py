"""Git status and commit for the folder open in Vision Studio, through the user's own git."""

import os
import subprocess

GIT_TIMEOUT_SECONDS = 120
_CONFLICTS = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}


class GitError(RuntimeError):
    """git is missing, failed or rejected the operation; the message can be shown to the user."""


def _git(cwd: str, *args: str) -> str:
    # A cloned repository's own config must not run a program just because its status is shown (core.fsmonitor).
    # Paths are names, never patterns. Without a terminal, git must fail instead of waiting for an answer.
    command = ["git", "-c", "core.fsmonitor=false", "--literal-pathspecs", *args]
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=GIT_TIMEOUT_SECONDS,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as e:
        raise GitError("No se encontró git en este equipo.") from e
    except subprocess.TimeoutExpired as e:
        raise GitError(f"git no respondió en {GIT_TIMEOUT_SECONDS} segundos.") from e
    if result.returncode != 0:
        output = (result.stderr or result.stdout).decode("utf-8", errors="replace").strip()
        raise GitError(output or f"git terminó con el código {result.returncode}.")
    return result.stdout.decode("utf-8", errors="replace")


def _is_inside_repository(path: str) -> bool:
    current = os.path.realpath(path)
    while True:
        if os.path.exists(os.path.join(current, ".git")):
            return True
        parent = os.path.dirname(current)
        if parent == current:
            return False
        current = parent


def _branch_name(header: str) -> str:
    name = header.removeprefix("## ").removeprefix("No commits yet on ")
    return "sin rama" if name.startswith("HEAD (") else name.split("...")[0]


def _parse_status(output: str) -> tuple[str, list[dict]]:
    """Branch and changes from `git status --porcelain=v1 -z --branch`."""
    fields = iter(output.split("\0"))
    branch = _branch_name(next(fields, ""))
    changes = []
    for field in fields:
        if not field:
            continue
        code, path = field[:2], field[3:]
        # Renames and copies are followed by a field with the original path.
        original = next(fields, None) if "R" in code or "C" in code else None
        if code == "??":
            state = "U"
        elif code in _CONFLICTS:
            state = "!"
        else:
            state = code.strip()[-1]
        changes.append({"path": path, "original_path": original, "state": state})
    return branch, changes


def read_status(folder: str) -> dict:
    """Changes under `folder`; paths are relative to `root`, the top of its repository."""
    if not _is_inside_repository(folder):
        return {"is_repository": False, "root": None, "branch": None, "changes": []}
    root = _git(folder, "rev-parse", "--show-toplevel").strip()
    output = _git(folder, "status", "--porcelain=v1", "-z", "--branch", "--untracked-files=all", "--", ".")
    branch, changes = _parse_status(output)
    return {"is_repository": True, "root": root, "branch": branch, "changes": changes}


def commit(folder: str, files: list[str], message: str) -> dict:
    """Commits exactly `files`, leaving any other change (staged or not) out, and returns the new status."""
    if not message.strip():
        raise GitError("Escribe un mensaje para el commit.")
    status = read_status(folder)
    if not status["is_repository"]:
        raise GitError("La carpeta abierta no es un repositorio de git.")
    changes = {change["path"]: change for change in status["changes"]}
    # Only what git reports as changed under the open folder can be committed, so no path reaches outside it.
    if not files or any(path not in changes for path in files):
        raise GitError("La lista de cambios ya no coincide con el proyecto. Actualízala e inténtalo de nuevo.")
    if any(changes[path]["state"] == "!" for path in files):
        raise GitError("Hay archivos con conflictos sin resolver.")

    renamed_from = [changes[p]["original_path"] for p in files if changes[p]["state"] == "R"]
    paths = [*files, *(path for path in renamed_from if path)]
    untracked = [path for path in files if changes[path]["state"] == "U"]
    if untracked:
        _git(status["root"], "add", "--", *untracked)
    _git(status["root"], "commit", "-m", message.strip(), "--only", "--", *paths)
    return read_status(folder)
