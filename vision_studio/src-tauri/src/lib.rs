mod backend_sidecar;
mod workspace_guard;

use scraper::{Html, Selector};
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::Mutex;
use tauri::{AppHandle, RunEvent, State};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};

#[derive(Debug, Serialize, Deserialize)]
pub struct ExecutionResult {
    pub stdout: String,
    pub stderr: String,
    pub exit_code: i32,
}

#[tauri::command]
fn greet(name: &str) -> String {
    format!("Hello, {}! You've been greeted from Rust!", name)
}

/// Workspace root owned by Rust. The WebView can request a change, but only
/// the user can grant it through a native dialog.
#[derive(Default)]
struct WorkspaceState(Mutex<Option<PathBuf>>);

fn current_root(state: &State<'_, WorkspaceState>) -> Result<PathBuf, String> {
    state
        .0
        .lock()
        .map_err(|_| "Estado del workspace corrupto".to_string())?
        .clone()
        .ok_or_else(|| "No hay un workspace autorizado. Selecciona una carpeta de proyecto.".to_string())
}

/// Shows a native OS confirmation dialog. Scripts in the WebView cannot click it.
async fn confirm_natively(app: AppHandle, title: String, message: String, ok_label: String) -> Result<bool, String> {
    tauri::async_runtime::spawn_blocking(move || {
        app.dialog()
            .message(message)
            .title(title)
            .kind(MessageDialogKind::Warning)
            .buttons(MessageDialogButtons::OkCancelCustom(ok_label, "Cancelar".to_string()))
            .blocking_show()
    })
    .await
    .map_err(|e| format!("No se pudo mostrar el diálogo de confirmación: {}", e))
}

#[tauri::command]
async fn set_workspace_root(app: AppHandle, state: State<'_, WorkspaceState>, path: String) -> Result<String, String> {
    let root = workspace_guard::canonical_root(Path::new(&path))?;
    if current_root(&state).ok().as_deref() == Some(root.as_path()) {
        return Ok(root.display().to_string());
    }

    let approved = confirm_natively(
        app,
        "Vision Studio: acceso al workspace".to_string(),
        format!(
            "El agente podrá leer y escribir archivos, y pedir permiso para ejecutar comandos, dentro de:\n\n{}\n\n¿Autorizar esta carpeta?",
            root.display()
        ),
        "Autorizar".to_string(),
    )
    .await?;
    if !approved {
        return Err("Acceso al workspace denegado por el usuario".to_string());
    }

    *state.0.lock().map_err(|_| "Estado del workspace corrupto".to_string())? = Some(root.clone());
    Ok(root.display().to_string())
}

#[tauri::command]
async fn read_file_content(state: State<'_, WorkspaceState>, path: String) -> Result<String, String> {
    let root = current_root(&state)?;
    let file_path = workspace_guard::resolve_within(&root, &path)?;
    if !file_path.is_file() {
        return Err(format!("El archivo no existe: {}", path));
    }
    fs::read_to_string(&file_path).map_err(|e| format!("Error al leer archivo: {}", e))
}

#[tauri::command]
async fn write_file_content(state: State<'_, WorkspaceState>, path: String, content: String) -> Result<String, String> {
    let root = current_root(&state)?;
    let file_path = workspace_guard::resolve_within(&root, &path)?;
    if let Some(parent) = file_path.parent() {
        if !parent.exists() {
            fs::create_dir_all(parent).map_err(|e| format!("Error al crear directorios padres: {}", e))?;
        }
    }
    fs::write(&file_path, content).map_err(|e| format!("Error al escribir archivo: {}", e))?;
    Ok(format!("Archivo guardado correctamente en: {}", file_path.display()))
}

#[tauri::command]
async fn execute_powershell_command(
    app: AppHandle,
    state: State<'_, WorkspaceState>,
    command: String,
    cwd: Option<String>,
) -> Result<ExecutionResult, String> {
    let root = current_root(&state)?;
    let work_dir = match cwd.as_deref().map(str::trim) {
        Some(dir) if !dir.is_empty() => workspace_guard::resolve_within(&root, dir)?,
        _ => root.clone(),
    };
    if !work_dir.is_dir() {
        return Err(format!("La carpeta de trabajo no existe: {}", work_dir.display()));
    }

    // Always ask, whatever the permission level chosen in the UI.
    let approved = confirm_natively(
        app,
        "Vision Studio: ejecutar comando".to_string(),
        workspace_guard::describe_command(&command, &work_dir),
        "Ejecutar".to_string(),
    )
    .await?;
    if !approved {
        return Err("Comando rechazado por el usuario".to_string());
    }

    let output = tauri::async_runtime::spawn_blocking(move || {
        Command::new("powershell.exe")
            .args(["-NoProfile", "-NonInteractive", "-Command", &command])
            .current_dir(work_dir)
            .output()
    })
    .await
    .map_err(|e| format!("Error al ejecutar comando PowerShell: {}", e))?
    .map_err(|e| format!("Error al ejecutar comando PowerShell: {}", e))?;

    Ok(ExecutionResult {
        stdout: String::from_utf8_lossy(&output.stdout).to_string(),
        stderr: String::from_utf8_lossy(&output.stderr).to_string(),
        exit_code: output.status.code().unwrap_or(-1),
    })
}

#[tauri::command]
async fn web_search_duckduckgo(query: String) -> Result<String, String> {
    let client = reqwest::Client::builder()
        .user_agent("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
        .build()
        .map_err(|e| e.to_string())?;
    
    let res = client.post("https://lite.duckduckgo.com/lite/")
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
            greet, 
            web_search_duckduckgo,
            read_file_content,
            write_file_content,
            execute_powershell_command,
            set_workspace_root
        ])
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app, event| {
            if matches!(event, RunEvent::ExitRequested { .. } | RunEvent::Exit) {
                backend_sidecar::stop(app);
            }
        });
}
