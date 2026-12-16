//! 色板：浅色/深色两套取值。

use winreg::enums::HKEY_CURRENT_USER;
use winreg::RegKey;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Rgba(pub u8, pub u8, pub u8, pub u8);

pub const fn hex(v: u32) -> Rgba {
    Rgba(
        ((v >> 16) & 0xff) as u8,
        ((v >> 8) & 0xff) as u8,
        (v & 0xff) as u8,
        255,
    )
}

pub struct Palette {
    pub bg: Rgba,
    pub fg: Rgba,
    pub sub: Rgba,
    pub accent: Rgba,
    pub accent_l1: Rgba,
    pub accent_l2: Rgba,
    pub accent_l3: Rgba,
    pub accent_d1: Rgba,
    pub on_accent: Rgba,
    pub btn_bg: Rgba,
    pub btn_hover: Rgba,
    pub btn_pressed: Rgba,
    pub btn_border: Rgba,
    pub btn_edge: Rgba,
    pub field_bg: Rgba,
    pub field_bg_focus: Rgba,
    pub field_border: Rgba,
    pub field_bottom: Rgba,
    pub control_fg: Rgba,
    pub track: Rgba,
    pub check_border: Rgba,
    pub check_bg: Rgba,
    pub close_hover: Rgba,
    pub close_fg: Rgba,
    pub green: Rgba,
    pub warning: Rgba,
}

pub const LIGHT: Palette = Palette {
    bg: hex(0xffffff),
    fg: hex(0x282828),
    sub: hex(0x787878),
    accent: hex(0x0078d4),
    accent_l1: hex(0x007edf),
    accent_l2: hex(0x3896df),
    accent_l3: hex(0x4ea0df),
    accent_d1: hex(0x005a9f),
    on_accent: hex(0xffffff),
    btn_bg: hex(0xffffff),
    btn_hover: hex(0xfcfcfc),
    btn_pressed: hex(0xfdfdfd),
    btn_border: hex(0xececec),
    btn_edge: hex(0xd0d0d0),
    field_bg: hex(0xffffff),
    field_bg_focus: hex(0xffffff),
    field_border: hex(0xf2f2f2),
    field_bottom: hex(0x9b9b9b),
    control_fg: hex(0x000000),
    track: hex(0x9b9b9b),
    check_border: hex(0x838383),
    check_bg: hex(0xf9f9f9),
    close_hover: hex(0xe81123),
    close_fg: hex(0xffffff),
    green: hex(0x4caf50),
    warning: hex(0xc42b1c),
};

pub const DARK: Palette = Palette {
    bg: hex(0x202020),
    fg: hex(0xffffff),
    sub: hex(0xa0a0a0),
    accent: hex(0x29a2ff),
    accent_l1: hex(0x3aa9ff),
    accent_l2: hex(0x58b6ff),
    accent_l3: hex(0x74c3ff),
    accent_d1: hex(0x2592e6),
    on_accent: hex(0x000000),
    btn_bg: hex(0x2e2e2e),
    btn_hover: hex(0x333333),
    btn_pressed: hex(0x272727),
    btn_border: hex(0x2c2c2c),
    btn_edge: hex(0x323232),
    field_bg: hex(0x2e2e2e),
    field_bg_focus: hex(0x1f1f1f),
    field_border: hex(0x323232),
    field_bottom: hex(0x999999),
    control_fg: hex(0xffffff),
    track: hex(0x5a5a5a),
    check_border: hex(0x8a8a8a),
    check_bg: hex(0x2e2e2e),
    close_hover: hex(0xc42b1c),
    close_fg: hex(0xffffff),
    green: hex(0x4caf50),
    warning: hex(0xff99a4),
};

pub fn palette(dark: bool) -> &'static Palette {
    if dark {
        &DARK
    } else {
        &LIGHT
    }
}

pub fn is_dark_theme_value(apps_use_light_theme: Option<u32>) -> bool {
    apps_use_light_theme == Some(0)
}

pub fn system_theme_is_dark() -> bool {
    let hkcu = RegKey::predef(HKEY_CURRENT_USER);
    let value = hkcu
        .open_subkey(r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        .and_then(|key| key.get_value::<u32, _>("AppsUseLightTheme"))
        .ok();
    is_dark_theme_value(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dark_theme_only_when_apps_use_light_theme_is_zero() {
        assert!(is_dark_theme_value(Some(0)));
        assert!(!is_dark_theme_value(Some(1)));
        assert!(!is_dark_theme_value(None));
    }
}
