#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::{
    net::TcpListener,
    sync::{mpsc, Mutex},
    time::Duration,
};
use tauri::{Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_shell::{
    process::{CommandChild, CommandEvent},
    ShellExt,
};

type Backend = Mutex<Option<CommandChild>>;

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .setup(|app| {
            let addr = TcpListener::bind("127.0.0.1:0")?.local_addr()?;
            let origin = format!("http://{addr}");
            let (mut events, child) = app
                .shell()
                .sidecar("autoresearch-server")?
                .args(["serve", "--no-browser", "--port"])
                .arg(addr.port().to_string())
                .set_process_group(true)
                .kill_on_drop(true)
                .spawn()?;

            // Wait for this child's successful bind. A TCP probe alone could
            // mistake a different process occupying the port for our sidecar.
            let (ready, startup) = mpsc::channel();
            let expected = origin.clone();
            tauri::async_runtime::spawn(async move {
                while let Some(event) = events.recv().await {
                    match event {
                        CommandEvent::Stderr(bytes) | CommandEvent::Stdout(bytes) => {
                            let line = String::from_utf8_lossy(&bytes);
                            if line.contains("Uvicorn running on") && line.contains(&expected) {
                                let _ = ready.send(());
                            }
                        }
                        CommandEvent::Terminated(_) => break,
                        _ => {}
                    }
                }
            });
            startup.recv_timeout(Duration::from_secs(120))?;

            // The sidecar serves the same built React client as the Web CLI.
            // No shell or filesystem permissions are granted to web content.
            let url = origin.parse::<tauri::Url>()?;
            let local = url.origin();
            WebviewWindowBuilder::new(app, "main", WebviewUrl::External(url))
                .title("AutoResearch")
                .inner_size(1320.0, 860.0)
                .min_inner_size(860.0, 600.0)
                .disable_drag_drop_handler()
                .on_navigation(move |target| target.origin() == local)
                .build()?;
            app.manage(Backend::new(Some(child)));
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("Unable to launch the AutoResearch workbench")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                if let Some(child) = app.state::<Backend>().lock().unwrap().take() {
                    // PyInstaller one-file bundles start a second process.
                    let _ = child.kill();
                }
            }
        });
}
