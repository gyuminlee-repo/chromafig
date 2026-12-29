use std::collections::VecDeque;
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

use serde::Serialize;
use tauri::{AppHandle, Manager, RunEvent, State, Url, WindowEvent};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_opener::OpenerExt;
use tauri_plugin_shell::{
    process::{CommandChild, CommandEvent},
    ShellExt,
};
use tauri_plugin_updater::UpdaterExt;

const SIDECAR_NAME: &str = "chromafig-sidecar";
const HANDSHAKE_PREFIX: &str = "CHROMAFIG_URL ";
/// Same limit as scripts/smoke_sidecar.py, so a start the smoke test passes is not killed here.
const STARTUP_TIMEOUT: Duration = Duration::from_secs(120);
/// The sidecar finishes requests in progress (an export writing its files) for up to
/// DRAIN_TIMEOUT (600 s, chromafig/cli.py) after "quit" and then exits by itself. The host
/// kills it only if it is still running after that, so a running export is never cut short.
const SHUTDOWN_TIMEOUT: Duration = Duration::from_secs(620);
const STDERR_TAIL_LINES: usize = 40;
const RELEASES_PAGE: &str = "https://github.com/gyuminlee-repo/chromafig/releases/latest";
/// Manifest entry of the AppImage. A .deb install has no updater bundle of its own, so it
/// reads the version from this entry and is sent to the download page instead.
const APPIMAGE_TARGET: &str = "linux-x86_64-appimage";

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
    /// group (POSIX) or job object (Windows) if it is still running after
    /// SHUTDOWN_TIMEOUT. An idle sidecar exits at once, so this returns at once. The onefile bootloader starts the interpreter as a second process, so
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
            .wait_timeout_while(exited, SHUTDOWN_TIMEOUT, |done| !*done)
            .unwrap();
        if !*exited {
            drop(exited);
            if let Err(e) = child.kill() {
                eprintln!("[chromafig] could not stop the sidecar: {e}");
            }
        }
    }
}

/// Asks a yes/no question with the given button labels. The native dialog blocks, so it runs
/// on a blocking thread and the async runtime stays free.
async fn ask(app: &AppHandle, title: &str, message: String, yes: &str, no: &str) -> bool {
    let app = app.clone();
    let (title, yes, no) = (title.to_string(), yes.to_string(), no.to_string());
    tauri::async_runtime::spawn_blocking(move || {
        app.dialog()
            .message(message)
            .title(title)
            .buttons(MessageDialogButtons::OkCancelCustom(yes, no))
            .blocking_show()
    })
    .await
    .unwrap_or(false)
}

/// A Linux package install (.deb) is sent to the release page instead, since the manifest
/// only carries the AppImage for Linux. The bundle type is the one the build wrote into the
/// binary, the same value the updater uses to pick its manifest entry.
fn installs_in_place() -> bool {
    use tauri::utils::{config::BundleType, platform::bundle_type};
    !matches!(
        bundle_type(),
        Some(BundleType::Deb | BundleType::Rpm | BundleType::Pacman)
    )
}

/// Looks for a newer signed release once at start-up. Being offline or behind a proxy is
/// not an error for the user: the check is logged and the app carries on.
async fn offer_update(app: AppHandle, sidecar: Arc<Sidecar>) {
    let in_place = installs_in_place();
    let checked = match app.updater_builder() {
        builder if in_place => builder.build(),
        builder => builder.target(APPIMAGE_TARGET).build(),
    };
    let update = match checked {
        Ok(updater) => updater.check().await,
        Err(e) => Err(e),
    };
    let update = match update {
        Ok(Some(update)) => update,
        Ok(None) => return,
        Err(e) => {
            eprintln!("[chromafig] update check skipped: {e}");
            return;
        }
    };
    let found = format!(
        "chromafig {} is available. This copy is {}.",
        update.version, update.current_version
    );
    if !in_place {
        let message = format!("{found}\n\nThis copy was installed from the .deb package, which chromafig does not replace itself. Download the new .deb from the release page.");
        if ask(&app, "Update chromafig", message, "Open download page", "Later").await {
            if let Err(e) = app.opener().open_url(RELEASES_PAGE, None::<&str>) {
                eprintln!("[chromafig] could not open {RELEASES_PAGE}: {e}");
            }
        }
        return;
    }
    let message = format!("{found}\n\nUpdate now? chromafig downloads the new version, checks its signature, installs it and starts again. Changes not saved yet stay in the autosave and are offered when chromafig opens the sequence again.");
    if !ask(&app, "Update chromafig", message, "Update now", "Later").await {
        return;
    }
    let bytes = match update.download(|_, _| {}, || {}).await {
        Ok(bytes) => bytes,
        Err(e) => {
            // Nothing was stopped yet, so chromafig simply carries on.
            let message = format!("The download of chromafig {} failed: {e}\n\nchromafig keeps running. The new version can be downloaded from {RELEASES_PAGE}.", update.version);
            show_error(&app, message).await;
            return;
        }
    };
    // The installer replaces the sidecar program, so the server must be stopped first.
    // The stop waits for a running export, so it runs on a blocking thread.
    let stopping = sidecar.clone();
    if let Err(e) = tauri::async_runtime::spawn_blocking(move || stopping.shutdown()).await {
        eprintln!("[chromafig] could not wait for the sidecar to stop: {e}");
    }
    match update.install(bytes) {
        Ok(()) => app.restart(),
        Err(e) => {
            // The server is stopped, so the open page could no longer save anything:
            // start this version again once the user has read the error.
            let message = format!("The update to chromafig {} failed: {e}\n\nchromafig starts again with the version installed now. The new version can be downloaded from {RELEASES_PAGE}.", update.version);
            show_error(&app, message).await;
            app.restart();
        }
    }
}

async fn show_error(app: &AppHandle, message: String) {
    let app = app.clone();
    let _ = tauri::async_runtime::spawn_blocking(move || {
        app.dialog()
            .message(message)
            .kind(MessageDialogKind::Error)
            .title("Update chromafig")
            .blocking_show();
    })
    .await;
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
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .manage(sidecar.clone())
        .invoke_handler(tauri::generate_handler![startup_status])
        .setup(move |app| {
            if let Some(window) = app.get_webview_window("main") {
                *sidecar.local_page.lock().unwrap() = window.url().ok();
            }
            start_sidecar(app.handle(), sidecar.clone());
            tauri::async_runtime::spawn(offer_update(app.handle().clone(), sidecar.clone()));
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
