mod backend_sidecar;
mod workspace;

use scraper::{Html, Selector};
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::Path;
use std::process::Command;
use tauri::{AppHandle, RunEvent, State};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};

use workspace::{
    describe_command, display_path, resolve_existing, resolve_for_write, validate_workspace_root,
    WorkspaceState, MAX_READ_BYTES,
};

#[derive(Debug, Serialize, Deserialize)]
pub struct ExecutionResult {
    pub stdout: String,
    pub stderr: String,
    pub exit_code: i32,
}

/// Shows a native OS confirmation dialog. Scripts in the webview cannot click it.
async fn confirm_natively(
    app: AppHandle,
    title: &'static str,
    message: String,
    ok_label: &'static str,
) -> Result<bool, String> {
    tauri::async_runtime::spawn_blocking(move || {
        app.dialog()
            .message(message)
            .title(title)
            .kind(MessageDialogKind::Warning)
            .buttons(MessageDialogButtons::OkCancelCustom(
                ok_label.into(),
                "Cancelar".into(),
            ))
            .blocking_show()
    })
    .await
    .map_err(|e| format!("No se pudo mostrar la confirmación: {}", e))
}

/// Opens a folder as the workspace. File and shell commands are confined to it afterwards.
/// The webview can request a folder, but only the user can grant it, through a native dialog.
#[tauri::command]
async fn set_workspace(
    app: AppHandle,
    state: State<'_, WorkspaceState>,
    path: String,
) -> Result<String, String> {
    let root = validate_workspace_root(Path::new(&path))?;
    let shown = display_path(&root).display().to_string();
    if state.root().ok().as_deref() == Some(root.as_path()) {
        return Ok(shown);
    }
    let approved = confirm_natively(
        app,
        "Vision Studio: acceso al proyecto",
        format!(
            "El agente podrá leer y escribir archivos, y pedir permiso para ejecutar comandos, dentro de:\n\n{}\n\n¿Autorizar esta carpeta?",
            shown
        ),
        "Autorizar",
    )
    .await?;
    if !approved {
        return Err("El usuario no autorizó el acceso a la carpeta.".to_string());
    }
    *state
        .0
        .lock()
        .map_err(|_| "Estado del proyecto no disponible.".to_string())? = Some(root);
    Ok(shown)
}

#[tauri::command]
async fn read_file_content(
    state: State<'_, WorkspaceState>,
    path: String,
) -> Result<String, String> {
    let file_path = resolve_existing(&state.root()?, &path)?;
    let size = fs::metadata(&file_path)
        .map_err(|e| format!("Error al leer archivo: {}", e))?
        .len();
    if size > MAX_READ_BYTES {
        return Err(format!(
            "El archivo pesa {} bytes y supera el límite de {} bytes.",
            size, MAX_READ_BYTES
        ));
    }
    fs::read_to_string(&file_path).map_err(|e| format!("Error al leer archivo: {}", e))
}

#[tauri::command]
async fn write_file_content(
    state: State<'_, WorkspaceState>,
    path: String,
    content: String,
) -> Result<String, String> {
    let file_path = resolve_for_write(&state.root()?, &path)?;
    if let Some(parent) = file_path.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("Error al crear directorios padres: {}", e))?;
    }
    fs::write(&file_path, content).map_err(|e| format!("Error al escribir archivo: {}", e))?;
    Ok(format!(
        "Archivo guardado correctamente en: {}",
        display_path(&file_path).display()
    ))
}

/// Runs one PowerShell command in `work_dir` with UTF-8 output and no flashing console window on Windows.
fn run_powershell(command: &str, work_dir: &Path) -> Result<ExecutionResult, String> {
    let script = format!(
        "[Console]::InputEncoding = [Console]::OutputEncoding = $OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n{command}"
    );
    let mut cmd = Command::new("powershell.exe");
    cmd.args(["-NoProfile", "-NonInteractive", "-Command", &script])
        .current_dir(display_path(work_dir));
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    let output = cmd
        .output()
        .map_err(|e| format!("Error al ejecutar comando PowerShell: {}", e))?;
    Ok(ExecutionResult {
        stdout: String::from_utf8_lossy(&output.stdout).to_string(),
        stderr: String::from_utf8_lossy(&output.stderr).to_string(),
        exit_code: output.status.code().unwrap_or(-1),
    })
}

/// Runs a PowerShell command inside the workspace after the user confirms it in a native dialog.
/// The confirmation happens in Rust so script injected into the webview cannot skip it.
#[tauri::command]
async fn execute_powershell_command(
    app: AppHandle,
    state: State<'_, WorkspaceState>,
    command: String,
    cwd: Option<String>,
) -> Result<ExecutionResult, String> {
    let root = state.root()?;
    let work_dir = match cwd.filter(|c| !c.trim().is_empty()) {
        Some(dir) => resolve_existing(&root, &dir)?,
        None => root,
    };
    if !work_dir.is_dir() {
        return Err(format!(
            "El directorio de trabajo no es una carpeta: {}",
            display_path(&work_dir).display()
        ));
    }

    // Always ask, whatever the permission level chosen in the UI.
    let approved = confirm_natively(
        app,
        "Confirmar comando",
        describe_command(&command, &work_dir),
        "Ejecutar",
    )
    .await?;
    if !approved {
        return Err("El usuario rechazó la ejecución del comando.".to_string());
    }

    tauri::async_runtime::spawn_blocking(move || run_powershell(&command, &work_dir))
        .await
        .map_err(|e| format!("Error al ejecutar comando PowerShell: {}", e))?
}

#[tauri::command]
async fn web_search_duckduckgo(query: String) -> Result<String, String> {
    let client = reqwest::Client::builder()
        .user_agent("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
        .build()
        .map_err(|e| e.to_string())?;

    let res = client
        .post("https://lite.duckduckgo.com/lite/")
        .form(&[("q", &query)])
        .send()
        .await
        .map_err(|e| e.to_string())?;

    let body = res.text().await.map_err(|e| e.to_string())?;

    let document = Html::parse_document(&body);
    let snippet_selector = Selector::parse(".result-snippet").unwrap();

    let mut results = String::from("Resultados de búsqueda en DuckDuckGo:\n");
    let mut found = false;
    let mut count = 0;

    for element in document.select(&snippet_selector) {
        if count >= 5 {
            break;
        }
        let text = element.text().collect::<Vec<_>>().join(" ");
        let text = text.trim();
        if !text.is_empty() {
            results.push_str(&format!("- {}\n", text));
            found = true;
            count += 1;
        }
    }

    if !found {
        return Ok("No se encontraron resultados relevantes.".to_string());
    }

    Ok(results)
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .manage(WorkspaceState::default())
        .manage(backend_sidecar::BackendProcess::default())
        .setup(|app| {
            backend_sidecar::start(app.handle());
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            web_search_duckduckgo,
            set_workspace,
            read_file_content,
            write_file_content,
            execute_powershell_command
        ])
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app, event| {
            if matches!(event, RunEvent::ExitRequested { .. } | RunEvent::Exit) {
                backend_sidecar::stop(app);
            }
        });
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;

    #[test]
    fn run_powershell_preserves_utf8_cwd_and_exit_code() {
        let dir = tempfile::tempdir().unwrap();
        let folder = dir.path().join("carpeta prueba ñandú");
        fs::create_dir_all(&folder).unwrap();
        let canonical = fs::canonicalize(&folder).unwrap();

        let res = run_powershell(
            "(Get-Location).Path; Write-Output 'áéíóú ñandú café'",
            &canonical,
        )
        .unwrap();
        assert_eq!(res.exit_code, 0);
        assert!(res.stdout.contains("carpeta prueba ñandú"), "stdout: {}", res.stdout);
        assert!(!res.stdout.contains(r"\\?\"), "stdout: {}", res.stdout);
        assert!(res.stdout.contains("áéíóú ñandú café"), "stdout: {}", res.stdout);

        let failed = run_powershell("exit 7", &canonical).unwrap();
        assert_eq!(failed.exit_code, 7);
    }
}
