#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use color_card_installer::constants;

fn main() {
    std::hint::black_box(constants::WINDOW_TITLE_UNINSTALL);
}
