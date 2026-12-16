#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use color_card_installer::constants;
use color_card_installer::core::flow;

static PAYLOAD: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/payload.zip"));

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.iter().any(|arg| arg == "--elevated-install") {
        std::process::exit(flow::run_elevated_install_worker(&args, PAYLOAD));
    }
    std::hint::black_box(PAYLOAD);
    let _ = constants::WINDOW_TITLE_INSTALLER;
}
