use serde::Serialize;
use std::io::{self, IsTerminal, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::thread;
use std::time::{Duration, Instant};

pub const AMDS_WINGET_ID: &str = "Apple.AppleMobileDeviceSupport";
pub const ITUNES_WINGET_ID: &str = "Apple.iTunes";
pub const APPLE_DEVICES_STORE_ID: &str = "9NP83LWLPZ9K";
pub const AMDS_DIRECT_MSI_URL: &str = "https://swcdn.apple.com/content/downloads/20/49/047-76422/qcw2a7028lr8yp4rdkrfyzkvlhi9q1gg2g/AppleMobileDeviceSupport64.msi";
pub const AMDS_DIRECT_MSI_SHA256: &str = "b60533fb54e7bd81ffc52d99678a9cce04e58cb54a76281bd7b1309f20d360e9";

#[derive(Debug, Serialize)]
pub struct TcpCheck {
    pub ok: bool,
    pub detail: String,
}

#[derive(Debug, Serialize)]
pub struct ServiceEntry {
    pub name: String,
    pub status: String,
    pub display_name: String,
}

#[derive(Debug, Serialize)]
pub struct UsbDeviceEntry {
    pub status: String,
    pub class: String,
    pub friendly_name: String,
    pub instance_id: String,
}

#[derive(Debug, Serialize)]
pub struct DriverSetupInfo {
    pub is_admin: bool,
    pub winget: Option<String>,
    pub recommended_package: String,
    pub direct_msi_url: String,
}

#[derive(Debug, Serialize)]
pub struct ToolPaths {
    pub lldb: Option<String>,
    pub lldb_dap: Option<String>,
    pub llvm_symbolizer: Option<String>,
    pub rcodesign: Option<String>,
    pub xcross_device_rust: String,
}

#[derive(Debug, Serialize)]
pub struct DoctorReport {
    pub host_os: String,
    pub engine: String,
    pub usbmuxd_tcp_27015: TcpCheck,
    pub apple_services: Vec<ServiceEntry>,
    pub amds_running: bool,
    pub apple_software: Vec<String>,
    pub usb_apple_devices: Vec<UsbDeviceEntry>,
    pub usb_problem_devices: Vec<UsbDeviceEntry>,
    pub driver_setup: DriverSetupInfo,
    pub tools: ToolPaths,
    pub ready_for_usb: bool,
    pub ready_for_device: bool,
    pub recommendations: Vec<String>,
}

#[derive(Debug, Serialize)]
pub struct DriverSetupResult {
    pub ok: bool,
    pub action: String,
    pub method: String,
    pub detail: String,
    pub install_rc: Option<i32>,
    pub install_output: Option<String>,
    pub doctor: DoctorReport,
}

pub fn repo_root() -> PathBuf {
    if let Ok(env_root) = std::env::var("XCROSS_ROOT") {
        let p = PathBuf::from(env_root);
        if p.exists() {
            return p;
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        let mut cur = exe.parent();
        while let Some(dir) = cur {
            if dir.join("toolchain").join("llvm").exists() || dir.join("tools").join("xcross-pack").exists() {
                return dir.to_path_buf();
            }
            cur = dir.parent();
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

pub fn find_llvm_tool(name: &str) -> Option<PathBuf> {
    let candidate = repo_root().join("toolchain").join("llvm").join("bin").join(name);
    if candidate.exists() {
        return Some(candidate);
    }
    which_in_path(name)
}

pub fn find_rcodesign() -> Option<PathBuf> {
    if let Ok(env_p) = std::env::var("XCROSS_RCODESIGN") {
        let p = PathBuf::from(env_p);
        if p.exists() {
            return Some(p);
        }
    }
    let root = repo_root().join("toolchain").join("rcodesign");
    if let Some(found) = find_file_recursive(&root, "rcodesign.exe", 4) {
        return Some(found);
    }
    which_in_path("rcodesign.exe").or_else(|| which_in_path("rcodesign"))
}

fn find_file_recursive(dir: &Path, filename: &str, max_depth: usize) -> Option<PathBuf> {
    if max_depth == 0 || !dir.exists() {
        return None;
    }
    let entries = std::fs::read_dir(dir).ok()?;
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_file() && path.file_name().and_then(|s| s.to_str()) == Some(filename) {
            return Some(path);
        }
        if path.is_dir() {
            if let Some(found) = find_file_recursive(&path, filename, max_depth - 1) {
                return Some(found);
            }
        }
    }
    None
}

pub fn which_in_path(name: &str) -> Option<PathBuf> {
    let path_var = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path_var) {
        let cand = dir.join(name);
        if cand.is_file() {
            return Some(cand);
        }
    }
    None
}

pub fn check_usbmuxd() -> TcpCheck {
    let addr: SocketAddr = "127.0.0.1:27015".parse().unwrap();
    match TcpStream::connect_timeout(&addr, Duration::from_secs(1)) {
        Ok(_) => TcpCheck {
            ok: true,
            detail: "TCP 127.0.0.1:27015 reachable".into(),
        },
        Err(e) => TcpCheck {
            ok: false,
            detail: format!("TCP 127.0.0.1:27015 unreachable ({e})"),
        },
    }
}

fn wait_usbmuxd(timeout_secs: u64) -> TcpCheck {
    let deadline = Instant::now() + Duration::from_secs(timeout_secs);
    let mut last = check_usbmuxd();
    while !last.ok && Instant::now() < deadline {
        thread::sleep(Duration::from_millis(700));
        last = check_usbmuxd();
    }
    last
}

fn run_ps(cmd: &str) -> String {
    if !cfg!(windows) {
        return String::new();
    }
    Command::new("powershell")
        .args(["-NoProfile", "-Command", cmd])
        .output()
        .ok()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .unwrap_or_default()
}

pub fn is_windows_admin() -> bool {
    if !cfg!(windows) {
        return false;
    }
    let out = run_ps(
        "([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)",
    );
    out.eq_ignore_ascii_case("true")
}

fn query_apple_services() -> Vec<ServiceEntry> {
    let svc_out = run_ps(
        "Get-Service *Apple* -ErrorAction SilentlyContinue | ForEach-Object { \"$($_.Name)|$($_.Status)|$($_.DisplayName)\" }",
    );
    let mut apple_services = Vec::new();
    for line in svc_out.lines() {
        let parts: Vec<&str> = line.splitn(3, '|').collect();
        if parts.len() == 3 {
            apple_services.push(ServiceEntry {
                name: parts[0].to_string(),
                status: parts[1].to_string(),
                display_name: parts[2].to_string(),
            });
        }
    }
    apple_services
}

fn start_amds_service() -> (bool, String) {
    if !cfg!(windows) {
        return (false, "Only supported on Windows".into());
    }
    let script = if is_windows_admin() {
        "Set-Service 'Apple Mobile Device Service' -StartupType Automatic -ErrorAction SilentlyContinue; Start-Service 'Apple Mobile Device Service'; exit 0"
    } else {
        "$p = Start-Process powershell -Verb RunAs -Wait -PassThru -ArgumentList @('-NoProfile','-Command',\"Set-Service 'Apple Mobile Device Service' -StartupType Automatic -ErrorAction SilentlyContinue; Start-Service 'Apple Mobile Device Service'\"); exit $p.ExitCode"
    };
    match Command::new("powershell")
        .args(["-NoProfile", "-Command", script])
        .output()
    {
        Ok(o) if o.status.success() => (true, "Started Apple Mobile Device Service".into()),
        Ok(o) => {
            let msg = format!(
                "{} {}",
                String::from_utf8_lossy(&o.stdout).trim(),
                String::from_utf8_lossy(&o.stderr).trim()
            );
            (
                false,
                if msg.trim().is_empty() {
                    format!("rc={:?}", o.status.code())
                } else {
                    msg
                },
            )
        }
        Err(e) => (false, e.to_string()),
    }
}

fn install_via_winget(pkg_id: &str, msstore: bool) -> (bool, i32, String) {
    let Some(winget) = which_in_path("winget.exe") else {
        return (false, -1, "winget.exe not found in PATH".into());
    };
    let mut cmd = Command::new(winget);
    cmd.args([
        "install",
        "--id",
        pkg_id,
        "-e",
        "--accept-package-agreements",
        "--accept-source-agreements",
    ]);
    if msstore {
        cmd.args(["--source", "msstore"]);
    }
    match cmd.output() {
        Ok(o) => {
            let rc = o.status.code().unwrap_or(-1);
            let combined = format!(
                "{}\n{}",
                String::from_utf8_lossy(&o.stdout),
                String::from_utf8_lossy(&o.stderr)
            );
            let tail: String = combined
                .chars()
                .rev()
                .take(2000)
                .collect::<String>()
                .chars()
                .rev()
                .collect();
            let ok = rc == 0 || rc == -1978335189;
            (ok, rc, tail.trim().to_string())
        }
        Err(e) => (false, -1, e.to_string()),
    }
}

fn install_via_direct_msi() -> (bool, i32, String) {
    let admin = is_windows_admin();
    let ps_install = if admin {
        "Start-Process msiexec.exe -Wait -PassThru -ArgumentList @('/i', $msi, '/qn', '/norestart')"
    } else {
        "Start-Process msiexec.exe -Verb RunAs -Wait -PassThru -ArgumentList @('/i', $msi, '/qn', '/norestart')"
    };
    let ps = format!(
        "$dir = Join-Path $env:TEMP 'XCodeCross'; New-Item -ItemType Directory -Force -Path $dir | Out-Null; \
         $msi = Join-Path $dir 'AppleMobileDeviceSupport64.msi'; \
         $need = $true; \
         if (Test-Path $msi) {{ if ((Get-FileHash $msi -Algorithm SHA256).Hash.ToLower() -eq '{sha}') {{ $need = $false }} }}; \
         if ($need) {{ Invoke-WebRequest -Uri '{url}' -OutFile $msi -UseBasicParsing }}; \
         $hash = (Get-FileHash $msi -Algorithm SHA256).Hash.ToLower(); \
         if ($hash -ne '{sha}') {{ Write-Error \"SHA256 mismatch: $hash\"; exit 99 }}; \
         $p = {ps_install}; exit $p.ExitCode",
        sha = AMDS_DIRECT_MSI_SHA256,
        url = AMDS_DIRECT_MSI_URL,
        ps_install = ps_install
    );
    match Command::new("powershell")
        .args(["-NoProfile", "-Command", &ps])
        .output()
    {
        Ok(o) => {
            let rc = o.status.code().unwrap_or(-1);
            let combined = format!(
                "{}\n{}",
                String::from_utf8_lossy(&o.stdout),
                String::from_utf8_lossy(&o.stderr)
            );
            let ok = rc == 0 || rc == 3010;
            (ok, rc, combined.trim().to_string())
        }
        Err(e) => (false, -1, e.to_string()),
    }
}

pub fn ensure_driver_ready(
    source: &str,
    yes: bool,
    prompt_if_interactive: bool,
    check_only: bool,
) -> DriverSetupResult {
    let tcp = check_usbmuxd();
    if tcp.ok {
        return DriverSetupResult {
            ok: true,
            action: "already_ready".into(),
            method: "none".into(),
            detail: tcp.detail,
            install_rc: None,
            install_output: None,
            doctor: run_doctor(),
        };
    }

    let services = query_apple_services();
    let has_amds = services
        .iter()
        .any(|s| s.name.to_lowercase().contains("apple mobile device"));

    if check_only {
        return DriverSetupResult {
            ok: false,
            action: "check_only".into(),
            method: if has_amds {
                "start_service".into()
            } else {
                source.into()
            },
            detail: if has_amds {
                "Apple Mobile Device Service 已安装但未启动".into()
            } else {
                format!("缺少 Apple Mobile Device Support ({AMDS_WINGET_ID})")
            },
            install_rc: None,
            install_output: None,
            doctor: run_doctor(),
        };
    }

    if has_amds {
        let (started, msg) = start_amds_service();
        if started {
            let check = wait_usbmuxd(12);
            if check.ok {
                return DriverSetupResult {
                    ok: true,
                    action: "started_service".into(),
                    method: "start_service".into(),
                    detail: format!("{msg}; {}", check.detail),
                    install_rc: Some(0),
                    install_output: None,
                    doctor: run_doctor(),
                };
            }
        }
    }

    if !yes {
        if prompt_if_interactive && io::stdin().is_terminal() {
            eprint!(
                "\n[XCodeCross] 未检测到 Apple USB 驱动 / Apple Mobile Device Service (127.0.0.1:27015)。\n\
                 是否立即自动安装官方轻量驱动包 ({AMDS_WINGET_ID})？[Y/n] "
            );
            let _ = io::stderr().flush();
            let mut input = String::new();
            let _ = io::stdin().read_line(&mut input);
            let ans = input.trim().to_lowercase();
            if !(ans.is_empty() || ans == "y" || ans == "yes") {
                return DriverSetupResult {
                    ok: false,
                    action: "declined_by_user".into(),
                    method: source.into(),
                    detail: "用户取消了自动安装驱动。".into(),
                    install_rc: None,
                    install_output: None,
                    doctor: run_doctor(),
                };
            }
        } else {
            return DriverSetupResult {
                ok: false,
                action: "confirmation_required".into(),
                method: source.into(),
                detail: "非交互模式下未传 --yes，已跳过自动安装。请追加 --yes 或执行 setup-driver --yes。".into(),
                install_rc: None,
                install_output: None,
                doctor: run_doctor(),
            };
        }
    }

    let (method_used, install_ok, install_rc, install_output) = match source {
        "auto" | "amds" => {
            if which_in_path("winget.exe").is_some() {
                let (ok, rc, out) = install_via_winget(AMDS_WINGET_ID, false);
                if ok || source == "amds" {
                    (format!("winget:{AMDS_WINGET_ID}"), ok, rc, out)
                } else {
                    let (ok2, rc2, out2) = install_via_direct_msi();
                    (
                        "msi-direct:AppleMobileDeviceSupport64.msi".into(),
                        ok2,
                        rc2,
                        out2,
                    )
                }
            } else if source == "auto" {
                let (ok2, rc2, out2) = install_via_direct_msi();
                (
                    "msi-direct:AppleMobileDeviceSupport64.msi".into(),
                    ok2,
                    rc2,
                    out2,
                )
            } else {
                (
                    format!("winget:{AMDS_WINGET_ID}"),
                    false,
                    -1,
                    "winget.exe not found".into(),
                )
            }
        }
        "msi-direct" => {
            let (ok, rc, out) = install_via_direct_msi();
            (
                "msi-direct:AppleMobileDeviceSupport64.msi".into(),
                ok,
                rc,
                out,
            )
        }
        "itunes" => {
            let (ok, rc, out) = install_via_winget(ITUNES_WINGET_ID, false);
            (format!("winget:{ITUNES_WINGET_ID}"), ok, rc, out)
        }
        "apple-devices" => {
            let (ok, rc, out) = install_via_winget(APPLE_DEVICES_STORE_ID, true);
            (
                format!("winget-msstore:{APPLE_DEVICES_STORE_ID}"),
                ok,
                rc,
                out,
            )
        }
        other => {
            return DriverSetupResult {
                ok: false,
                action: "invalid_source".into(),
                method: other.into(),
                detail: format!("不支持的安装源: {other}"),
                install_rc: None,
                install_output: None,
                doctor: run_doctor(),
            };
        }
    };

    let post_services = query_apple_services();
    if post_services
        .iter()
        .any(|s| s.name.to_lowercase().contains("apple mobile device") && !s.status.eq_ignore_ascii_case("running"))
    {
        let _ = start_amds_service();
    }

    let check = wait_usbmuxd(15);
    DriverSetupResult {
        ok: check.ok,
        action: if check.ok {
            "installed_and_ready".into()
        } else {
            "install_finished_but_usbmuxd_unreachable".into()
        },
        method: method_used,
        detail: if install_ok {
            check.detail
        } else {
            format!("install_rc={install_rc}; {}", check.detail)
        },
        install_rc: Some(install_rc),
        install_output: Some(install_output),
        doctor: run_doctor(),
    }
}

pub fn run_doctor() -> DoctorReport {
    let tcp = check_usbmuxd();
    let apple_services = query_apple_services();

    let usb_out = run_ps(
        "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -match 'VID_05AC' -or $_.FriendlyName -match 'Apple|iPad|iPhone' } | ForEach-Object { \"$($_.Status)|$($_.Class)|$($_.FriendlyName)|$($_.InstanceId)\" }",
    );
    let mut usb_apple_devices = Vec::new();
    for line in usb_out.lines() {
        let parts: Vec<&str> = line.splitn(4, '|').collect();
        if parts.len() == 4 {
            usb_apple_devices.push(UsbDeviceEntry {
                status: parts[0].to_string(),
                class: parts[1].to_string(),
                friendly_name: parts[2].to_string(),
                instance_id: parts[3].to_string(),
            });
        }
    }

    let prob_out = run_ps(
        "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object { $_.Class -eq 'USB' -and $_.Status -eq 'Error' } | ForEach-Object { \"$($_.Status)|$($_.Class)|$($_.FriendlyName)|$($_.InstanceId)\" }",
    );
    let mut usb_problem_devices = Vec::new();
    for line in prob_out.lines() {
        let parts: Vec<&str> = line.splitn(4, '|').collect();
        if parts.len() == 4 {
            usb_problem_devices.push(UsbDeviceEntry {
                status: parts[0].to_string(),
                class: parts[1].to_string(),
                friendly_name: parts[2].to_string(),
                instance_id: parts[3].to_string(),
            });
        }
    }

    let sw_out = run_ps(
        "$a = @(Get-AppxPackage *Apple* -ErrorAction SilentlyContinue | ForEach-Object { \"Store:$($_.Name) $($_.Version)\" }); \
         $b = @(Get-ItemProperty HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*, HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -match 'Apple Mobile Device|iTunes|Apple Application' } | ForEach-Object { \"MSI:$($_.DisplayName) $($_.DisplayVersion)\" }); \
         ($a + $b) -join \"`n\"",
    );
    let apple_software: Vec<String> = sw_out
        .lines()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();

    let amds_running = apple_services
        .iter()
        .any(|s| s.status.eq_ignore_ascii_case("running"));

    let mut recommendations = Vec::new();
    if !tcp.ok {
        if apple_services.is_empty() && apple_software.is_empty() {
            recommendations.push(format!(
                "未检测到 Apple Mobile Device Service (usbmuxd)。可执行 `setup-driver --yes` 或 `doctor --fix --yes` 自动安装官方轻量驱动 ({AMDS_WINGET_ID})。"
            ));
        } else {
            recommendations.push(
                "检测到已安装苹果组件但 127.0.0.1:27015 未监听，可执行 `setup-driver --yes` 自动启动 'Apple Mobile Device Service' 服务。".into(),
            );
        }
    }
    if usb_apple_devices.is_empty() {
        if !usb_problem_devices.is_empty() {
            recommendations.push(
                "未检测到 Apple USB 设备 (VID_05AC)，但发现存在报错的未知 USB 设备（设备描述符请求失败）。请排查数据线是否损坏/仅支持充电，或更换主板原生 USB 口重插。".into(),
            );
        } else {
            recommendations.push(
                "当前未检测到 USB 接入的 Apple 设备 (VID_05AC)。请使用带数据传输功能的 USB 线连接 iPad/iPhone 并解锁屏幕。".into(),
            );
        }
    }

    let exe_self = std::env::current_exe()
        .map(|p| p.display().to_string())
        .unwrap_or_default();

    let ready_for_usb = tcp.ok;
    let ready_for_device = tcp.ok && !usb_apple_devices.is_empty();

    DoctorReport {
        host_os: std::env::consts::OS.to_string(),
        engine: "xcross-device (Rust / idevice 0.1.69)".to_string(),
        usbmuxd_tcp_27015: tcp,
        apple_services,
        amds_running,
        apple_software,
        usb_apple_devices,
        usb_problem_devices,
        driver_setup: DriverSetupInfo {
            is_admin: is_windows_admin(),
            winget: which_in_path("winget.exe").map(|p| p.display().to_string()),
            recommended_package: AMDS_WINGET_ID.into(),
            direct_msi_url: AMDS_DIRECT_MSI_URL.into(),
        },
        tools: ToolPaths {
            lldb: find_llvm_tool("lldb.exe").map(|p| p.display().to_string()),
            lldb_dap: find_llvm_tool("lldb-dap.exe").map(|p| p.display().to_string()),
            llvm_symbolizer: find_llvm_tool("llvm-symbolizer.exe").map(|p| p.display().to_string()),
            rcodesign: find_rcodesign().map(|p| p.display().to_string()),
            xcross_device_rust: exe_self,
        },
        ready_for_usb,
        ready_for_device,
        recommendations,
    }
}
