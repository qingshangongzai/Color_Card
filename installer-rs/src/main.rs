#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use color_card_installer::core::flow;
use color_card_installer::ui;

static PAYLOAD: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/payload.zip"));

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.iter().any(|arg| arg == "--elevated-install") {
        std::process::exit(flow::run_elevated_install_worker(&args, PAYLOAD));
    }
    ui::run_installer(PAYLOAD);
}
