use std::collections::VecDeque;
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

use serde::Serialize;
use tauri::{AppHandle, Manager, RunEvent, State, Url, WindowEvent};
use tauri_plugin_shell::{
    process::{CommandChild, CommandEvent},
    ShellExt,
};

const SIDECAR_NAME: &str = "chromafig-sidecar";
const HANDSHAKE_PREFIX: &str = "CHROMAFIG_URL ";
const STARTUP_TIMEOUT: Duration = Duration::from_secs(60);
const SHUTDOWN_GRACE: Duration = Duration::from_secs(3);
const STDERR_TAIL_LINES: usize = 40;

/// Parses the sidecar handshake line. Only `http://127.0.0.1:<port>/` exactly
/// is accepted, so the window can never be sent anywhere but the local server.
pub fn parse_handshake(line: &str) -> Option<Url> {
    let rest = line
        .trim_end_matches(['\r', '\n'])
        .strip_prefix(HANDSHAKE_PREFIX)?;
    let url = Url::parse(rest).ok()?;
    let valid = url.as_str() == rest
        && url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
        && url.port().is_some()
        && url.path() == "/"
        && url.query().is_none()
        && url.fragment().is_none()
        && url.username().is_empty()
        && url.password().is_none();
    valid.then_some(url)
}

#[derive(Clone, Serialize)]
#[serde(tag = "state", rename_all = "lowercase")]
enum Startup {
    Starting,
    Ready { url: String },
    Failed { message: String },
}

struct Sidecar {
    startup: Mutex<Startup>,
    child: Mutex<Option<CommandChild>>,
    output_tail: Mutex<VecDeque<String>>,
    exited: Mutex<bool>,
    exited_signal: Condvar,
    local_page: Mutex<Option<Url>>,
}

impl Sidecar {
    fn new() -> Self {
        Self {
            startup: Mutex::new(Startup::Starting),
            child: Mutex::new(None),
            output_tail: Mutex::new(VecDeque::new()),
            exited: Mutex::new(false),
            exited_signal: Condvar::new(),
            local_page: Mutex::new(None),
        }
    }

    fn remember_output(&self, line: &str) {
        let mut tail = self.output_tail.lock().unwrap();
        if tail.len() == STDERR_TAIL_LINES {
            tail.pop_front();
        }
        tail.push_back(line.trim_end().to_string());
    }

    fn fail(&self, app: &AppHandle, reason: &str) -> bool {
        let tail: Vec<String> = self.output_tail.lock().unwrap().iter().cloned().collect();
        let message = if tail.is_empty() {
            format!("{reason}\n\nThe sidecar printed nothing on stderr.")
        } else {
            format!("{reason}\n\nLast sidecar output:\n{}", tail.join("\n"))
        };
        {
            let mut startup = self.startup.lock().unwrap();
            if matches!(*startup, Startup::Failed { .. }) {
                return false;
            }
            *startup = Startup::Failed { message };
        }
        eprintln!("[chromafig] {reason}");
        let local_page = self.local_page.lock().unwrap().clone();
        if let (Some(window), Some(page)) = (app.get_webview_window("main"), local_page) {
            let on_local_page = window.url().map(|u| u == page).unwrap_or(false);
            if !on_local_page {
                if let Err(e) = window.navigate(page) {
                    eprintln!("[chromafig] could not return to the startup page: {e}");
                }
            }
        }
        true
    }

    /// Asks the sidecar to stop with a "quit" line, then kills its whole process
    /// group (POSIX) or job object (Windows) if it is still running after the grace
    /// period. The onefile bootloader starts the interpreter as a second process, so
    /// killing only the direct child would leave the server running.
    fn shutdown(&self) {
        let Some(mut child) = self.child.lock().unwrap().take() else {
            return;
        };
        if let Err(e) = child.write(b"quit\n") {
            eprintln!("[chromafig] could not ask the sidecar to stop: {e}");
        }
        let exited = self.exited.lock().unwrap();
        let (exited, _) = self
            .exited_signal
            .wait_timeout_while(exited, SHUTDOWN_GRACE, |done| !*done)
            .unwrap();
        if !*exited {
            drop(exited);
            if let Err(e) = child.kill() {
                eprintln!("[chromafig] could not stop the sidecar: {e}");
            }
        }
    }
}

#[tauri::command]
fn startup_status(sidecar: State<'_, Arc<Sidecar>>) -> Startup {
    sidecar.startup.lock().unwrap().clone()
}

fn sequence_argument() -> Option<String> {
    std::env::args().skip(1).find(|a| !a.starts_with('-'))
}

fn start_sidecar(app: &AppHandle, sidecar: Arc<Sidecar>) {
    let mut args = vec!["--sidecar".to_string()];
    args.extend(sequence_argument());
    let spawned = app
        .shell()
        .sidecar(SIDECAR_NAME)
        .map(|command| command.args(args).set_process_group(true))
        .and_then(|command| command.spawn());
    let (mut events, child) = match spawned {
        Ok(pair) => pair,
        Err(e) => {
            sidecar.fail(app, &format!("Could not start {SIDECAR_NAME}: {e}"));
            return;
        }
    };
    *sidecar.child.lock().unwrap() = Some(child);

    let handle = app.clone();
    let state = sidecar.clone();
    tauri::async_runtime::spawn(async move {
        while let Some(event) = events.recv().await {
            match event {
                CommandEvent::Stdout(bytes) => {
                    let line = String::from_utf8_lossy(&bytes);
                    let starting = matches!(*state.startup.lock().unwrap(), Startup::Starting);
                    match parse_handshake(&line) {
                        Some(url) if starting => {
                            *state.startup.lock().unwrap() = Startup::Ready {
                                url: url.to_string(),
                            };
                            match handle.get_webview_window("main") {
                                Some(window) => {
                                    if let Err(e) = window.navigate(url) {
                                        state.fail(
                                            &handle,
                                            &format!("Could not open the chromafig page: {e}"),
                                        );
                                    }
                                }
                                None => eprintln!("[chromafig] main window is gone"),
                            }
                        }
                        _ => state.remember_output(&line),
                    }
                }
                CommandEvent::Stderr(bytes) => {
                    state.remember_output(&String::from_utf8_lossy(&bytes));
                }
                CommandEvent::Error(e) => state.remember_output(&format!("[error] {e}")),
                CommandEvent::Terminated(payload) => {
                    *state.exited.lock().unwrap() = true;
                    state.exited_signal.notify_all();
                    let shutting_down = state.child.lock().unwrap().is_none();
                    if !shutting_down {
                        let how = match (payload.code, payload.signal) {
                            (Some(code), _) => format!("exit code {code}"),
                            (None, Some(signal)) => format!("signal {signal}"),
                            _ => "unknown status".to_string(),
                        };
                        state.fail(&handle, &format!("The chromafig sidecar stopped ({how})."));
                    }
                    break;
                }
                _ => {}
            }
        }
    });

    let handle = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(STARTUP_TIMEOUT);
        if matches!(*sidecar.startup.lock().unwrap(), Startup::Starting) {
            sidecar.fail(
                &handle,
                &format!(
                    "The chromafig sidecar did not report its address within {} s.",
                    STARTUP_TIMEOUT.as_secs()
                ),
            );
            sidecar.shutdown();
        }
    });
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let sidecar = Arc::new(Sidecar::new());
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .manage(sidecar.clone())
        .invoke_handler(tauri::generate_handler![startup_status])
        .setup(move |app| {
            if let Some(window) = app.get_webview_window("main") {
                *sidecar.local_page.lock().unwrap() = window.url().ok();
            }
            start_sidecar(app.handle(), sidecar.clone());
            Ok(())
        })
        .on_window_event(|window, event| {
            if window.label() == "main" && matches!(event, WindowEvent::Destroyed) {
                window.state::<Arc<Sidecar>>().shutdown();
            }
        })
        .build(tauri::generate_context!())
        .expect("error while building chromafig");
    app.run(|app, event| {
        if matches!(event, RunEvent::Exit) {
            app.state::<Arc<Sidecar>>().shutdown();
        }
    });
}

#[cfg(test)]
mod tests {
    use super::parse_handshake;

    #[test]
    fn accepts_loopback_handshake() {
        let url = parse_handshake("CHROMAFIG_URL http://127.0.0.1:5123/").unwrap();
        assert_eq!(url.as_str(), "http://127.0.0.1:5123/");
        assert_eq!(url.port(), Some(5123));
        assert!(parse_handshake("CHROMAFIG_URL http://127.0.0.1:5123/\r\n").is_some());
    }

    #[test]
    fn rejects_other_hosts() {
        for line in [
            "CHROMAFIG_URL http://localhost:5123/",
            "CHROMAFIG_URL http://0.0.0.0:5123/",
            "CHROMAFIG_URL http://192.168.0.2:5123/",
            "CHROMAFIG_URL http://example.com:5123/",
            "CHROMAFIG_URL http://user@127.0.0.1:5123/",
            "CHROMAFIG_URL http://127.0.0.1.evil.com:5123/",
        ] {
            assert!(parse_handshake(line).is_none(), "{line}");
        }
    }

    #[test]
    fn rejects_other_schemes() {
        for line in [
            "CHROMAFIG_URL https://127.0.0.1:5123/",
            "CHROMAFIG_URL file:///etc/passwd",
            "CHROMAFIG_URL javascript:alert(1)",
            "CHROMAFIG_URL ws://127.0.0.1:5123/",
        ] {
            assert!(parse_handshake(line).is_none(), "{line}");
        }
    }

    #[test]
    fn rejects_malformed_lines() {
        for line in [
            "",
            "CHROMAFIG_URL",
            "CHROMAFIG_URL ",
            "CHROMAFIG_URL not a url",
            "chromafig_url http://127.0.0.1:5123/",
            "CHROMAFIG_URL  http://127.0.0.1:5123/",
            " CHROMAFIG_URL http://127.0.0.1:5123/",
            "CHROMAFIG_URL http://127.0.0.1/",
            "CHROMAFIG_URL http://127.0.0.1:5123",
            "CHROMAFIG_URL http://127.0.0.1:5123/api",
            "CHROMAFIG_URL http://127.0.0.1:5123/?x=1",
            "CHROMAFIG_URL http://127.0.0.1:5123/#x",
            "CHROMAFIG_URL http://127.0.0.1:5123/ trailing",
            "Serving at http://127.0.0.1:5123/",
        ] {
            assert!(parse_handshake(line).is_none(), "{line:?}");
        }
    }
}
