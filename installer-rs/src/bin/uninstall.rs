#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use color_card_installer::constants;
use color_card_installer::core::uninstall;

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.iter().any(|arg| arg == "--uninstall-worker") {
        std::process::exit(uninstall::run_uninstall_worker(&args));
    }
    std::hint::black_box(constants::WINDOW_TITLE_UNINSTALL);
}
