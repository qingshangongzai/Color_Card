#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use color_card_installer::constants;

static PAYLOAD: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/payload.zip"));

fn main() {
    std::hint::black_box(PAYLOAD);
    let _ = constants::WINDOW_TITLE_INSTALLER;
}
