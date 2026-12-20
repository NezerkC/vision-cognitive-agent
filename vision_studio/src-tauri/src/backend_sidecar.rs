//! Lifecycle of the frozen Python backend shipped inside the installer.
//!
//! PyInstaller produces a one-folder build (`vision-backend.exe` plus `_internal/`), which is
//! bundled as a resource directory (`$RESOURCE/backend/`) and spawned from here.

use std::fs::{self, File};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::Duration;

use tauri::{AppHandle, Manager};

/// Port the React frontend uses to reach the backend gateway.
pub const BACKEND_PORT: u16 = 8000;
/// Set to a truthy value to keep the app from spawning its own backend.
pub const EXTERNAL_BACKEND_ENV: &str = "VISION_BACKEND_EXTERNAL";
/// Resource subdirectory holding the one-folder backend build.
pub const BACKEND_RESOURCE_DIR: &str = "backend";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SkipReason {
    DebugBuild,
    ExternalRequested,
    PortInUse,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SpawnDecision {
    Spawn,
    Skip(SkipReason),
}

/// Path of the backend executable inside the app resource directory.
pub fn backend_exe_path(resource_dir: &Path) -> PathBuf {
    let file_name = if cfg!(windows) { "vision-backend.exe" } else { "vision-backend" };
    resource_dir.join(BACKEND_RESOURCE_DIR).join(file_name)
}

/// Decides whether the app should launch its own backend.
///
/// `port_in_use` is only evaluated when the cheaper checks did not already decide,
/// so debug builds never probe the network.
pub fn decide_spawn(
    debug_build: bool,
    external_env: Option<&str>,
    port_in_use: impl FnOnce() -> bool,
) -> SpawnDecision {
    if debug_build {
        return SpawnDecision::Skip(SkipReason::DebugBuild);
    }
    if external_env.is_some_and(is_truthy) {
        return SpawnDecision::Skip(SkipReason::ExternalRequested);
    }
    if port_in_use() {
        return SpawnDecision::Skip(SkipReason::PortInUse);
    }
    SpawnDecision::Spawn
}

fn is_truthy(value: &str) -> bool {
    matches!(value.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on")
}

/// True when something already accepts TCP connections on `addr`.
pub fn port_in_use(addr: SocketAddr, timeout: Duration) -> bool {
    TcpStream::connect_timeout(&addr, timeout).is_ok()
}

/// Backend child process owned by the app; kept in Tauri managed state.
#[derive(Default)]
pub struct BackendProcess(Mutex<Option<ManagedChild>>);

pub struct ManagedChild {
    child: Child,
    // Declared after `child` and dropped with it: closing the job kills any process
    // the backend may have started itself.
    #[cfg(windows)]
    _job: Option<job::KillOnCloseJob>,
}

/// Starts the bundled backend if the current build and environment call for it.
/// Never panics: a missing or broken backend only gets logged.
pub fn start(app: &AppHandle) {
    let external = std::env::var(EXTERNAL_BACKEND_ENV).ok();
    let decision = decide_spawn(cfg!(debug_assertions), external.as_deref(), || {
        port_in_use(SocketAddr::from((Ipv4Addr::LOCALHOST, BACKEND_PORT)), Duration::from_millis(300))
    });
    if let SpawnDecision::Skip(reason) = decision {
        log(&format!("not spawning the bundled backend: {reason:?}"));
        return;
    }

    let resource_dir = match app.path().resource_dir() {
        Ok(dir) => dir,
        Err(e) => return log(&format!("cannot resolve the resource dir: {e}")),
    };
    let exe = backend_exe_path(&resource_dir);
    if !exe.is_file() {
        return log(&format!("backend executable not found at {}", exe.display()));
    }

    match spawn(&exe, backend_log_file(app)) {
        Ok(managed) => {
            log(&format!("backend started (pid {}) from {}", managed.child.id(), exe.display()));
            if let Ok(mut slot) = app.state::<BackendProcess>().0.lock() {
                *slot = Some(managed);
            }
        }
        Err(e) => log(&format!("failed to start backend {}: {e}", exe.display())),
    }
}

/// Kills the backend (and, on Windows, everything in its job). Safe to call repeatedly.
pub fn stop(app: &AppHandle) {
    let managed = match app.state::<BackendProcess>().0.lock() {
        Ok(mut slot) => slot.take(),
        Err(_) => return log("backend state lock poisoned; cannot stop backend"),
    };
    if let Some(mut managed) = managed {
        let pid = managed.child.id();
        if let Err(e) = managed.child.kill() {
            log(&format!("failed to kill backend (pid {pid}): {e}"));
        }
        let _ = managed.child.wait();
        log(&format!("backend stopped (pid {pid})"));
    }
}

fn spawn(exe: &Path, log_file: Option<File>) -> std::io::Result<ManagedChild> {
    // A GUI app has no usable stdio to inherit, and some backend libraries call
    // `sys.stdout.isatty()`, so give the child real handles: a log file or NUL.
    let (stdout, stderr) = match log_file.and_then(|f| f.try_clone().ok().map(|c| (f, c))) {
        Some((out, err)) => (Stdio::from(out), Stdio::from(err)),
        None => (Stdio::null(), Stdio::null()),
    };

    let mut command = Command::new(exe);
    command.stdin(Stdio::null()).stdout(stdout).stderr(stderr);
    if let Some(dir) = exe.parent() {
        command.current_dir(dir);
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    let child = command.spawn()?;

    #[cfg(windows)]
    let job = match job::KillOnCloseJob::assign(&child) {
        Ok(job) => Some(job),
        Err(e) => {
            log(&format!("could not attach backend to a kill-on-close job: {e}"));
            None
        }
    };

    Ok(ManagedChild {
        child,
        #[cfg(windows)]
        _job: job,
    })
}

fn backend_log_file(app: &AppHandle) -> Option<File> {
    let dir = app.path().app_log_dir().ok()?;
    fs::create_dir_all(&dir).ok()?;
    File::create(dir.join("backend.log")).ok()
}

fn log(message: &str) {
    eprintln!("[backend-sidecar] {message}");
}

#[cfg(windows)]
mod job {
    //! Windows Job Object with KILL_ON_JOB_CLOSE: if the app exits or crashes, the OS
    //! closes the handle and terminates every process in the job.

    use std::io;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;
    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    };

    pub struct KillOnCloseJob(HANDLE);

    // The handle is an opaque kernel object reference, usable from any thread.
    unsafe impl Send for KillOnCloseJob {}

    impl KillOnCloseJob {
        pub fn assign(child: &Child) -> io::Result<Self> {
            // SAFETY: plain Win32 calls; the job handle is owned by `Self` and closed in Drop,
            // the process handle is borrowed from `child` for the duration of the call.
            unsafe {
                let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if handle.is_null() {
                    return Err(io::Error::last_os_error());
                }
                let job = Self(handle);

                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                let ok = SetInformationJobObject(
                    job.0,
                    JobObjectExtendedLimitInformation,
                    &info as *const _ as *const _,
                    std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                );
                if ok == 0 {
                    return Err(io::Error::last_os_error());
                }
                if AssignProcessToJobObject(job.0, child.as_raw_handle() as HANDLE) == 0 {
                    return Err(io::Error::last_os_error());
                }
                Ok(job)
            }
        }
    }

    impl Drop for KillOnCloseJob {
        fn drop(&mut self) {
            // SAFETY: the handle came from CreateJobObjectW and is closed exactly once.
            unsafe {
                CloseHandle(self.0);
            }
        }
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        use std::process::{Command, Stdio};
        use std::time::{Duration, Instant};

        #[test]
        fn closing_the_job_kills_the_assigned_process() {
            let mut child = Command::new("powershell.exe")
                .args(["-NoProfile", "-Command", "Start-Sleep -Seconds 30"])
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn()
                .unwrap();
            let job = KillOnCloseJob::assign(&child).unwrap();
            assert!(child.try_wait().unwrap().is_none());

            drop(job);

            let deadline = Instant::now() + Duration::from_secs(5);
            while child.try_wait().unwrap().is_none() {
                assert!(Instant::now() < deadline, "process survived closing its job");
                std::thread::sleep(Duration::from_millis(50));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn exe_path_lives_in_backend_resource_subdir() {
        let resource_dir = Path::new("C:/apps/vision_studio");
        let exe = backend_exe_path(resource_dir);
        assert_eq!(exe.parent(), Some(resource_dir.join("backend").as_path()));
        #[cfg(windows)]
        assert_eq!(exe.file_name().unwrap(), "vision-backend.exe");
    }

    #[test]
    fn debug_build_skips_without_probing_the_port() {
        let decision = decide_spawn(true, None, || panic!("port must not be probed in debug builds"));
        assert_eq!(decision, SpawnDecision::Skip(SkipReason::DebugBuild));
    }

    #[test]
    fn external_env_truthy_values_skip() {
        for value in ["1", "true", "TRUE", " yes ", "on"] {
            let decision = decide_spawn(false, Some(value), || panic!("port must not be probed"));
            assert_eq!(decision, SpawnDecision::Skip(SkipReason::ExternalRequested), "value {value:?}");
        }
    }

    #[test]
    fn external_env_falsy_values_do_not_skip() {
        for value in ["", "0", "false", "no"] {
            assert_eq!(decide_spawn(false, Some(value), || false), SpawnDecision::Spawn, "value {value:?}");
        }
    }

    #[test]
    fn busy_port_skips() {
        assert_eq!(decide_spawn(false, None, || true), SpawnDecision::Skip(SkipReason::PortInUse));
    }

    #[test]
    fn release_build_with_free_port_spawns() {
        assert_eq!(decide_spawn(false, None, || false), SpawnDecision::Spawn);
    }

    #[test]
    fn port_probe_detects_a_listener() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap();
        assert!(port_in_use(addr, Duration::from_millis(500)));
    }

    #[test]
    fn port_probe_reports_free_port() {
        let addr = {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            listener.local_addr().unwrap()
        };
        assert!(!port_in_use(addr, Duration::from_millis(500)));
    }
}
