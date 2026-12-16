use std::env;
use std::fs;
use std::path::{Path, PathBuf};

const VERSION_LINE_COUNT: usize = 6;
const ICON_REL_PATH: &str = "../logo/Color Card_logo.ico";
const MANIFEST_REL_PATH: &str = "assets/app.manifest";

struct VersionInfo {
    display_version: String,
    file_version: String,
    product_version: String,
    company: String,
    copyright: String,
    product_name: String,
}

struct ResourceTarget {
    bin_name: &'static str,
    description: &'static str,
    internal_name: &'static str,
    original_filename: &'static str,
}

fn main() {
    let manifest_dir = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap());
    let out_dir = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let version_path = manifest_dir.join("..").join("version.txt");
    let manifest_path = manifest_dir.join(MANIFEST_REL_PATH);
    let icon_path = manifest_dir.join(ICON_REL_PATH);

    println!("cargo:rerun-if-changed={}", version_path.display());
    println!("cargo:rerun-if-changed={}", manifest_path.display());
    println!("cargo:rerun-if-changed={}", icon_path.display());

    let info = read_version_info(&version_path);
    for (key, value) in [
        ("CC_DISPLAY_VERSION", &info.display_version),
        ("CC_FILE_VERSION", &info.file_version),
        ("CC_PRODUCT_VERSION", &info.product_version),
        ("CC_COMPANY", &info.company),
        ("CC_COPYRIGHT", &info.copyright),
        ("CC_PRODUCT_NAME", &info.product_name),
    ] {
        println!("cargo:rustc-env={key}={value}");
    }

    // rc.exe 在 crate 根目录执行，资源路径相对 crate 根解析
    for target in [
        ResourceTarget {
            bin_name: "installer",
            description: "取色卡 - Color Card (Installer)",
            internal_name: "installer",
            original_filename: "installer.exe",
        },
        ResourceTarget {
            bin_name: "uninstall",
            description: "取色卡 - Color Card (Uninstaller)",
            internal_name: "uninstall",
            original_filename: "uninstall.exe",
        },
    ] {
        let rc_path = out_dir.join(format!("{}.rc", target.bin_name));
        let rc_content = render_rc(&info, &target, ICON_REL_PATH, MANIFEST_REL_PATH);
        fs::write(&rc_path, rc_content)
            .unwrap_or_else(|e| panic!("写入 {} 失败: {e}", rc_path.display()));
        embed_resource::compile_for(&rc_path, [target.bin_name], embed_resource::NONE)
            .manifest_required()
            .unwrap_or_else(|e| panic!("编译 {} 资源失败: {e}", target.bin_name));
    }

    prepare_payload(&out_dir);
}

fn read_version_info(path: &Path) -> VersionInfo {
    let content = fs::read_to_string(path)
        .unwrap_or_else(|e| panic!("读取 {} 失败: {e}", path.display()));
    let lines: Vec<&str> = content.lines().map(str::trim).collect();
    assert_eq!(
        lines.len(),
        VERSION_LINE_COUNT,
        "{} 应包含 {VERSION_LINE_COUNT} 行",
        path.display()
    );
    VersionInfo {
        display_version: lines[0].to_string(),
        file_version: lines[1].to_string(),
        product_version: lines[2].to_string(),
        company: lines[3].to_string(),
        copyright: lines[4].to_string(),
        product_name: lines[5].to_string(),
    }
}

fn numeric_version(version: &str) -> [u16; 4] {
    let mut parts = [0u16; 4];
    for (index, part) in version.split('.').enumerate() {
        assert!(index < 4, "版本号最多 4 段: {version}");
        parts[index] = part
            .parse()
            .unwrap_or_else(|_| panic!("版本号段不是数字: {version}"));
    }
    parts
}

fn rc_escape(value: &str) -> String {
    value.replace('\\', "\\\\").replace('"', "\\\"")
}

fn render_rc(info: &VersionInfo, target: &ResourceTarget, icon: &str, manifest: &str) -> String {
    let file_numeric = numeric_version(&info.file_version);
    let product_numeric = numeric_version(&info.product_version);
    let file_numeric = format!(
        "{},{},{},{}",
        file_numeric[0], file_numeric[1], file_numeric[2], file_numeric[3]
    );
    let product_numeric = format!(
        "{},{},{},{}",
        product_numeric[0], product_numeric[1], product_numeric[2], product_numeric[3]
    );
    format!(
        "#pragma code_page(65001)\n\
\n\
1 ICON \"{icon}\"\n\
1 24 \"{manifest}\"\n\
\n\
1 VERSIONINFO\n\
FILEVERSION {file_numeric}\n\
PRODUCTVERSION {product_numeric}\n\
FILEFLAGSMASK 0x3fL\n\
FILEFLAGS 0x0L\n\
FILEOS 0x40004L\n\
FILETYPE 0x1L\n\
FILESUBTYPE 0x0L\n\
BEGIN\n\
  BLOCK \"StringFileInfo\"\n\
  BEGIN\n\
    BLOCK \"080404b0\"\n\
    BEGIN\n\
      VALUE \"CompanyName\", \"{company}\"\n\
      VALUE \"FileDescription\", \"{description}\"\n\
      VALUE \"FileVersion\", \"{file_version}\"\n\
      VALUE \"InternalName\", \"{internal_name}\"\n\
      VALUE \"LegalCopyright\", \"{copyright}\"\n\
      VALUE \"OriginalFilename\", \"{original_filename}\"\n\
      VALUE \"ProductName\", \"{product_name}\"\n\
      VALUE \"ProductVersion\", \"{product_version}\"\n\
    END\n\
  END\n\
  BLOCK \"VarFileInfo\"\n\
  BEGIN\n\
    VALUE \"Translation\", 0x804, 1200\n\
  END\n\
END\n",
        icon = icon,
        manifest = manifest,
        file_numeric = file_numeric,
        product_numeric = product_numeric,
        company = rc_escape(&info.company),
        description = rc_escape(target.description),
        file_version = rc_escape(&info.file_version),
        internal_name = rc_escape(target.internal_name),
        copyright = rc_escape(&info.copyright),
        original_filename = rc_escape(target.original_filename),
        product_name = rc_escape(&info.product_name),
        product_version = rc_escape(&info.product_version),
    )
}

fn prepare_payload(out_dir: &Path) {
    let dest = out_dir.join("payload.zip");
    let _ = fs::remove_file(&dest);
    println!("cargo:rerun-if-env-changed=COLOR_CARD_PAYLOAD");
    match env::var_os("COLOR_CARD_PAYLOAD") {
        Some(value) if !value.is_empty() => {
            let source = PathBuf::from(value);
            println!("cargo:rerun-if-changed={}", source.display());
            fs::copy(&source, &dest).unwrap_or_else(|e| {
                panic!("复制载荷 {} 到 {} 失败: {e}", source.display(), dest.display())
            });
        }
        _ => {
            fs::write(&dest, b"").unwrap_or_else(|e| panic!("写入空载荷占位失败: {e}"));
        }
    }
}
