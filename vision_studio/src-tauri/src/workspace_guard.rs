//! Path confinement for every filesystem and shell command exposed to the WebView.
//!
//! The WebView is untrusted: approval UI in React can be bypassed by any script
//! running in the page. Every path that reaches Rust must therefore be resolved
//! and checked against a workspace root that only Rust controls.

use std::path::{Component, Path, PathBuf};

/// Canonicalizes a workspace root and checks that it is an existing directory.
pub fn canonical_root(root: &Path) -> Result<PathBuf, String> {
    let canonical = root
        .canonicalize()
        .map_err(|_| format!("La carpeta del workspace no existe: {}", root.display()))?;
    if !canonical.is_dir() {
        return Err(format!("El workspace no es una carpeta: {}", root.display()));
    }
    Ok(canonical)
}

/// Resolves `requested` (relative to `root`, or absolute) and guarantees the
/// result stays inside `root`. `root` must already be canonical.
///
/// Paths that do not exist yet (new files, new folders) are accepted as long as
/// their nearest existing ancestor is inside `root` and the missing tail has no
/// `..` components.
pub fn resolve_within(root: &Path, requested: &str) -> Result<PathBuf, String> {
    let trimmed = requested.trim();
    if trimmed.is_empty() {
        return Err("Ruta vacía".to_string());
    }

    let requested_path = Path::new(trimmed);
    let candidate = if requested_path.is_absolute() {
        requested_path.to_path_buf()
    } else {
        root.join(requested_path)
    };

    // Split into the deepest existing ancestor and the missing tail.
    let mut existing = candidate.as_path();
    let mut missing_tail: Vec<Component> = Vec::new();
    while !existing.exists() {
        let name = existing
            .components()
            .next_back()
            .ok_or_else(|| format!("Ruta inválida: {}", trimmed))?;
        missing_tail.push(name);
        existing = existing
            .parent()
            .ok_or_else(|| format!("Ruta inválida: {}", trimmed))?;
    }

    let mut resolved = existing
        .canonicalize()
        .map_err(|e| format!("No se pudo resolver la ruta {}: {}", trimmed, e))?;
    for component in missing_tail.iter().rev() {
        match component {
            Component::Normal(part) => resolved.push(part),
            _ => return Err(format!("Ruta fuera del workspace: {}", trimmed)),
        }
    }

    // Component-wise comparison: "ws_evil" does not start with "ws".
    if !resolved.starts_with(root) {
        return Err(format!("Ruta fuera del workspace: {}", trimmed));
    }
    Ok(resolved)
}

/// Text shown in the native confirmation dialog before running a shell command.
/// The full command is always shown: truncating it would hide what is approved.
pub fn describe_command(command: &str, cwd: &Path) -> String {
    format!(
        "El agente quiere ejecutar este comando de PowerShell:\n\n{}\n\nCarpeta: {}\n\n¿Permitir la ejecución?",
        command,
        cwd.display()
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::sync::atomic::{AtomicUsize, Ordering};

    static COUNTER: AtomicUsize = AtomicUsize::new(0);

    /// Creates `<tmp>/<unique>/ws` and returns (canonical ws, canonical parent).
    fn sandbox() -> (PathBuf, PathBuf) {
        let n = COUNTER.fetch_add(1, Ordering::SeqCst);
        let parent = std::env::temp_dir().join(format!(
            "vision_guard_test_{}_{}",
            std::process::id(),
            n
        ));
        let ws = parent.join("ws");
        fs::create_dir_all(&ws).unwrap();
        (ws.canonicalize().unwrap(), parent.canonicalize().unwrap())
    }

    #[test]
    fn canonical_root_accepts_existing_directory() {
        let (ws, _) = sandbox();
        assert_eq!(canonical_root(&ws).unwrap(), ws);
    }

    #[test]
    fn canonical_root_rejects_missing_directory() {
        let (ws, _) = sandbox();
        assert!(canonical_root(&ws.join("missing")).is_err());
    }

    #[test]
    fn canonical_root_rejects_a_file() {
        let (ws, _) = sandbox();
        let file = ws.join("a.txt");
        fs::write(&file, "x").unwrap();
        assert!(canonical_root(&file).is_err());
    }

    #[test]
    fn relative_existing_file_inside_root_is_allowed() {
        let (ws, _) = sandbox();
        fs::write(ws.join("a.txt"), "x").unwrap();
        let resolved = resolve_within(&ws, "a.txt").unwrap();
        assert_eq!(resolved, ws.join("a.txt"));
    }

    #[test]
    fn absolute_path_inside_root_is_allowed() {
        let (ws, _) = sandbox();
        fs::write(ws.join("a.txt"), "x").unwrap();
        let abs = ws.join("a.txt");
        let resolved = resolve_within(&ws, abs.to_str().unwrap()).unwrap();
        assert_eq!(resolved, abs);
    }

    #[test]
    fn new_file_in_new_subfolder_inside_root_is_allowed() {
        let (ws, _) = sandbox();
        let resolved = resolve_within(&ws, "new/dir/file.txt").unwrap();
        assert_eq!(resolved, ws.join("new").join("dir").join("file.txt"));
    }

    #[test]
    fn parent_traversal_out_of_root_is_rejected() {
        let (ws, parent) = sandbox();
        fs::write(parent.join("secret.txt"), "x").unwrap();
        assert!(resolve_within(&ws, "../secret.txt").is_err());
    }

    #[test]
    fn traversal_hidden_in_missing_tail_is_rejected() {
        let (ws, _) = sandbox();
        assert!(resolve_within(&ws, "missing/../../escape.txt").is_err());
    }

    #[test]
    fn absolute_path_outside_root_is_rejected() {
        let (ws, parent) = sandbox();
        fs::write(parent.join("secret.txt"), "x").unwrap();
        let outside = parent.join("secret.txt");
        assert!(resolve_within(&ws, outside.to_str().unwrap()).is_err());
    }

    #[test]
    fn sibling_folder_sharing_the_root_prefix_is_rejected() {
        let (ws, parent) = sandbox();
        let evil = parent.join("ws_evil");
        fs::create_dir_all(&evil).unwrap();
        fs::write(evil.join("x.txt"), "x").unwrap();
        assert!(resolve_within(&ws, evil.join("x.txt").to_str().unwrap()).is_err());
    }

    #[test]
    fn empty_path_is_rejected() {
        let (ws, _) = sandbox();
        assert!(resolve_within(&ws, "").is_err());
        assert!(resolve_within(&ws, "   ").is_err());
    }

    #[test]
    fn command_description_shows_full_command_and_cwd() {
        let long = format!("Write-Output {}", "a".repeat(500));
        let text = describe_command(&long, Path::new("C:/ws"));
        assert!(text.contains(&long));
        assert!(text.contains("C:/ws"));
    }
}
