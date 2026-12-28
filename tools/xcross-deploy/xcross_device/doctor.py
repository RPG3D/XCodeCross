"""Host environment diagnostics and automatic Apple USB driver / AMDS setup."""

from __future__ import annotations

import hashlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

AMDS_WINGET_ID = "Apple.AppleMobileDeviceSupport"
ITUNES_WINGET_ID = "Apple.iTunes"
APPLE_DEVICES_STORE_ID = "9NP83LWLPZ9K"
AMDS_DIRECT_MSI_URL = (
    "https://swcdn.apple.com/content/downloads/20/49/047-76422/"
    "qcw2a7028lr8yp4rdkrfyzkvlhi9q1gg2g/AppleMobileDeviceSupport64.msi"
)
AMDS_DIRECT_MSI_SHA256 = "b60533fb54e7bd81ffc52d99678a9cce04e58cb54a76281bd7b1309f20d360e9"


def repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def find_llvm_tool(name: str) -> Path | None:
    directories = [repo_root() / "toolchain" / "llvm" / "bin"]
    if os.environ.get("XCROSS_LLVM_BIN"):
        directories.insert(0, Path(os.environ["XCROSS_LLVM_BIN"]))
    if os.environ.get("ProgramFiles"):
        directories.append(Path(os.environ["ProgramFiles"]) / "LLVM/bin")
    for directory in directories:
        candidate = directory / name
        if candidate.is_file():
            return candidate
    found = shutil.which(name)
    return Path(found) if found else None


def find_rcodesign() -> Path | None:
    env_p = os.environ.get("XCROSS_RCODESIGN")
    if env_p and Path(env_p).exists():
        return Path(env_p)
    root = repo_root() / "toolchain" / "rcodesign"
    if root.exists():
        matches = list(root.rglob("rcodesign.exe"))
        if matches:
            return matches[0]
    found = shutil.which("rcodesign")
    return Path(found) if found else None


def is_windows_admin() -> bool:
    if os.name != "nt":
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def check_usbmuxd_tcp(host: str = "127.0.0.1", port: int = 27015, timeout: float = 1.0) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"TCP {host}:{port} reachable"
    except OSError as exc:
        return False, f"TCP {host}:{port} unreachable ({exc})"


def wait_usbmuxd_tcp(timeout_sec: float = 15.0, interval: float = 0.7) -> tuple[bool, str]:
    deadline = time.monotonic() + timeout_sec
    last_msg = ""
    while time.monotonic() < deadline:
        ok, msg = check_usbmuxd_tcp(timeout=1.0)
        if ok:
            return True, msg
        last_msg = msg
        time.sleep(interval)
    return False, last_msg or "TCP 127.0.0.1:27015 unreachable (timeout)"


def _run_ps(ps_cmd: str, timeout: int = 15) -> str:
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return res.stdout.strip()
    except Exception:
        return ""


def check_windows_apple_services() -> list[dict[str, str]]:
    if os.name != "nt":
        return []
    out = _run_ps(
        "Get-Service *Apple* -ErrorAction SilentlyContinue | "
        "ForEach-Object { \"$($_.Name)|$($_.Status)|$($_.DisplayName)\" }"
    )
    items: list[dict[str, str]] = []
    for line in out.splitlines():
        parts = line.split("|", 2)
        if len(parts) == 3:
            items.append({"name": parts[0], "status": parts[1], "display_name": parts[2]})
    return items


def check_windows_apple_usb() -> list[dict[str, str]]:
    if os.name != "nt":
        return []
    out = _run_ps(
        "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
        "Where-Object { $_.InstanceId -match 'VID_05AC' -or $_.FriendlyName -match 'Apple|iPad|iPhone' } | "
        "ForEach-Object { \"$($_.Status)|$($_.Class)|$($_.FriendlyName)|$($_.InstanceId)\" }"
    )
    items: list[dict[str, str]] = []
    for line in out.splitlines():
        parts = line.split("|", 3)
        if len(parts) == 4:
            items.append(
                {
                    "status": parts[0],
                    "class": parts[1],
                    "friendly_name": parts[2],
                    "instance_id": parts[3],
                }
            )
    return items


def check_windows_usb_problems() -> list[dict[str, str]]:
    if os.name != "nt":
        return []
    out = _run_ps(
        "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Class -eq 'USB' -and $_.Status -eq 'Error' } | "
        "ForEach-Object { \"$($_.Status)|$($_.Class)|$($_.FriendlyName)|$($_.InstanceId)\" }"
    )
    items: list[dict[str, str]] = []
    for line in out.splitlines():
        parts = line.split("|", 3)
        if len(parts) == 4:
            items.append(
                {
                    "status": parts[0],
                    "class": parts[1],
                    "friendly_name": parts[2],
                    "instance_id": parts[3],
                }
            )
    return items


def check_apple_software_installed() -> list[str]:
    if os.name != "nt":
        return []
    out = _run_ps(
        "$a = @(Get-AppxPackage *Apple* -ErrorAction SilentlyContinue | ForEach-Object { \"Store:$($_.Name) $($_.Version)\" }); "
        "$b = @(Get-ItemProperty HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*, "
        "HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* -ErrorAction SilentlyContinue | "
        "Where-Object { $_.DisplayName -match 'Apple Mobile Device|iTunes|Apple Application' } | "
        "ForEach-Object { \"MSI:$($_.DisplayName) $($_.DisplayVersion)\" }); "
        "($a + $b) -join \"`n\""
    )
    return [line.strip() for line in out.splitlines() if line.strip()]


def start_amds_service() -> tuple[bool, str]:
    if os.name != "nt":
        return False, "Only supported on Windows"
    ps_start = (
        "$svc = Get-Service 'Apple Mobile Device Service' -ErrorAction SilentlyContinue; "
        "if (-not $svc) { exit 2 }; "
        "if ($svc.Status -ne 'Running') { Set-Service 'Apple Mobile Device Service' -StartupType Automatic -ErrorAction SilentlyContinue; Start-Service 'Apple Mobile Device Service' }; "
        "exit 0"
    )
    if is_windows_admin():
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_start],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if res.returncode == 0:
            return True, "Started Apple Mobile Device Service directly"
        return False, (res.stderr or res.stdout).strip() or f"rc={res.returncode}"

    # Non-admin: trigger UAC elevation to start Windows service
    elevate_cmd = (
        "$p = Start-Process powershell -Verb RunAs -Wait -PassThru "
        "-ArgumentList @('-NoProfile','-Command',\"Set-Service 'Apple Mobile Device Service' -StartupType Automatic -ErrorAction SilentlyContinue; Start-Service 'Apple Mobile Device Service'\"); "
        "exit $p.ExitCode"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", elevate_cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if res.returncode == 0:
        return True, "Started Apple Mobile Device Service (elevated)"
    return False, (res.stderr or res.stdout).strip() or f"UAC/service start failed rc={res.returncode}"


def _install_via_winget(pkg_id: str, msstore: bool = False, timeout: int = 300) -> tuple[bool, int, str]:
    winget = shutil.which("winget")
    if not winget:
        return False, -1, "winget.exe not found in PATH"
    cmd = [
        winget,
        "install",
        "--id",
        pkg_id,
        "-e",
        "--accept-package-agreements",
        "--accept-source-agreements",
    ]
    if msstore:
        cmd.extend(["--source", "msstore"])
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    # winget returns 0 on success; -1978335189 (0x8A15002B) means already installed with no upgrade
    ok = res.returncode in (0, -1978335189)
    return ok, res.returncode, combined[-2000:]


def _install_via_direct_msi(timeout: int = 300) -> tuple[bool, int, str]:
    cache_dir = Path(tempfile.gettempdir()) / "XCodeCross"
    cache_dir.mkdir(parents=True, exist_ok=True)
    msi_path = cache_dir / "AppleMobileDeviceSupport64.msi"

    need_download = True
    if msi_path.exists():
        digest = hashlib.sha256(msi_path.read_bytes()).hexdigest().lower()
        if digest == AMDS_DIRECT_MSI_SHA256:
            need_download = False

    if need_download:
        urllib.request.urlretrieve(AMDS_DIRECT_MSI_URL, msi_path)
        digest = hashlib.sha256(msi_path.read_bytes()).hexdigest().lower()
        if digest != AMDS_DIRECT_MSI_SHA256:
            return False, -2, f"SHA256 mismatch for AppleMobileDeviceSupport64.msi: {digest}"

    if is_windows_admin():
        res = subprocess.run(
            ["msiexec", "/i", str(msi_path), "/qn", "/norestart"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        ok = res.returncode in (0, 3010)
        return ok, res.returncode, ((res.stdout or "") + "\n" + (res.stderr or "")).strip()[-1000:]

    msi_escaped = str(msi_path).replace("'", "''")
    ps_cmd = (
        f"$p = Start-Process msiexec.exe -Verb RunAs -Wait -PassThru "
        f"-ArgumentList @('/i', '{msi_escaped}', '/qn', '/norestart'); "
        f"exit $p.ExitCode"
    )
    res = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    ok = res.returncode in (0, 3010)
    return ok, res.returncode, ((res.stdout or "") + "\n" + (res.stderr or "")).strip()[-1000:]


def ensure_driver_ready(
    source: str = "auto",
    yes: bool = False,
    prompt_if_interactive: bool = True,
    check_only: bool = False,
    timeout_sec: int = 300,
) -> dict[str, Any]:
    """
    Detect and (optionally with interactive prompt or --yes) install/start
    Apple Mobile Device Support (USB Driver + AMDS usbmuxd 127.0.0.1:27015).
    """
    usbmux_ok, usbmux_msg = check_usbmuxd_tcp()
    if usbmux_ok:
        return {
            "ok": True,
            "action": "already_ready",
            "method": "none",
            "detail": usbmux_msg,
            "doctor": run_doctor(),
        }

    services = check_windows_apple_services()
    has_amds = any("apple mobile device" in s["name"].lower() for s in services)

    if check_only:
        return {
            "ok": False,
            "action": "check_only",
            "method": "start_service" if has_amds else source,
            "needs_install": not has_amds,
            "needs_service_start": has_amds,
            "doctor": run_doctor(),
        }

    if has_amds:
        started, msg = start_amds_service()
        if started:
            ok_tcp, tcp_msg = wait_usbmuxd_tcp(timeout_sec=12.0)
            if ok_tcp:
                return {
                    "ok": True,
                    "action": "started_service",
                    "method": "start_service",
                    "detail": f"{msg}; {tcp_msg}",
                    "doctor": run_doctor(),
                }
        # If starting failed or port still unreachable, fall through to reinstall if requested

    if not yes:
        if prompt_if_interactive and sys.stdin.isatty():
            sys.stderr.write(
                "\n[XCodeCross] 未检测到 Apple USB 驱动 / Apple Mobile Device Service (127.0.0.1:27015)。\n"
                f"是否立即自动安装官方轻量驱动包 ({AMDS_WINGET_ID})？[Y/n] "
            )
            sys.stderr.flush()
            try:
                ans = input().strip().lower()
            except EOFError:
                ans = "n"
            if ans not in ("", "y", "yes"):
                return {
                    "ok": False,
                    "action": "declined_by_user",
                    "method": source,
                    "detail": "用户取消了自动安装驱动。",
                    "doctor": run_doctor(),
                }
        else:
            return {
                "ok": False,
                "action": "confirmation_required",
                "method": source,
                "detail": "非交互模式下未传 --yes，已跳过自动安装。请追加 --yes 或执行 setup-driver --yes。",
                "doctor": run_doctor(),
            }

    method_used = source
    install_ok = False
    install_rc = -1
    install_output = ""

    if source in ("auto", "amds"):
        if shutil.which("winget"):
            method_used = f"winget:{AMDS_WINGET_ID}"
            install_ok, install_rc, install_output = _install_via_winget(AMDS_WINGET_ID, timeout=timeout_sec)
        if not install_ok and source == "auto":
            method_used = "msi-direct:AppleMobileDeviceSupport64.msi"
            install_ok, install_rc, install_output = _install_via_direct_msi(timeout=timeout_sec)
    elif source == "msi-direct":
        method_used = "msi-direct:AppleMobileDeviceSupport64.msi"
        install_ok, install_rc, install_output = _install_via_direct_msi(timeout=timeout_sec)
    elif source == "itunes":
        method_used = f"winget:{ITUNES_WINGET_ID}"
        install_ok, install_rc, install_output = _install_via_winget(ITUNES_WINGET_ID, timeout=timeout_sec)
    elif source == "apple-devices":
        method_used = f"winget-msstore:{APPLE_DEVICES_STORE_ID}"
        install_ok, install_rc, install_output = _install_via_winget(
            APPLE_DEVICES_STORE_ID, msstore=True, timeout=timeout_sec
        )
    else:
        return {
            "ok": False,
            "action": "invalid_source",
            "method": source,
            "detail": f"不支持的安装源: {source}",
            "doctor": run_doctor(),
        }

    # Ensure AMDS service is running after installation
    post_services = check_windows_apple_services()
    if any("apple mobile device" in s["name"].lower() and s["status"].lower() != "running" for s in post_services):
        start_amds_service()

    tcp_ok, tcp_msg = wait_usbmuxd_tcp(timeout_sec=15.0)
    return {
        "ok": tcp_ok,
        "action": "installed_and_ready" if tcp_ok else "install_finished_but_usbmuxd_unreachable",
        "method": method_used,
        "install_ok": install_ok,
        "install_rc": install_rc,
        "install_output": install_output,
        "detail": tcp_msg,
        "doctor": run_doctor(),
    }


def run_doctor() -> dict[str, Any]:
    usbmux_ok, usbmux_msg = check_usbmuxd_tcp()
    services = check_windows_apple_services()
    usb_devices = check_windows_apple_usb()
    usb_problems = check_windows_usb_problems()
    apple_sw = check_apple_software_installed()

    pmd3_ver: str | None = None
    try:
        import importlib.metadata

        pmd3_ver = importlib.metadata.version("pymobiledevice3")
    except Exception:
        pmd3_ver = None

    pillow_ok = False
    try:
        import PIL  # noqa: F401

        pillow_ok = True
    except Exception:
        pillow_ok = False

    lldb_path = find_llvm_tool("lldb.exe")
    lldb_dap_path = find_llvm_tool("lldb-dap.exe")
    symbolizer_path = find_llvm_tool("llvm-symbolizer.exe")
    rcodesign_path = find_rcodesign()
    rust_device_bin = repo_root() / "bin" / "xcross-device.exe"
    winget_path = shutil.which("winget")

    recommendations: list[str] = []
    if not usbmux_ok:
        if not services and not apple_sw:
            recommendations.append(
                f"未检测到 Apple Mobile Device Service (usbmuxd)。可执行 `setup-driver --yes` 或 `doctor --fix --yes` 自动安装官方轻量驱动 ({AMDS_WINGET_ID})。"
            )
        else:
            recommendations.append(
                "检测到已安装苹果组件但 127.0.0.1:27015 未监听，可执行 `setup-driver --yes` 自动启动 'Apple Mobile Device Service' 服务。"
            )
    if not usb_devices:
        if usb_problems:
            recommendations.append(
                "未检测到 Apple USB 设备 (VID_05AC)，但发现存在报错的未知 USB 设备（设备描述符请求失败）。请排查数据线是否损坏/仅支持充电，或更换主板原生 USB 口重插。"
            )
        else:
            recommendations.append(
                "当前未检测到 USB 接入的 Apple 设备 (VID_05AC)。请使用带数据传输功能的 USB 线连接 iPad/iPhone 并解锁屏幕。"
            )
    if not pmd3_ver:
        recommendations.append(
            "当前 Python 环境缺少 pymobiledevice3，请使用 tools\\xcross-deploy\\.venv\\Scripts\\python.exe 或执行 pip install pymobiledevice3。"
        )

    amds_running = any(s["status"].lower() == "running" for s in services)

    return {
        "host_os": sys.platform,
        "python": sys.executable,
        "python_version": sys.version.split()[0],
        "pymobiledevice3_version": pmd3_ver,
        "pillow_available": pillow_ok,
        "usbmuxd_tcp_27015": {"ok": usbmux_ok, "detail": usbmux_msg},
        "apple_services": services,
        "amds_running": amds_running,
        "apple_software": apple_sw,
        "usb_apple_devices": usb_devices,
        "usb_problem_devices": usb_problems,
        "driver_setup": {
            "is_admin": is_windows_admin(),
            "winget": winget_path,
            "recommended_package": AMDS_WINGET_ID,
            "direct_msi_url": AMDS_DIRECT_MSI_URL,
        },
        "tools": {
            "lldb": str(lldb_path) if lldb_path else None,
            "lldb_dap": str(lldb_dap_path) if lldb_dap_path else None,
            "llvm_symbolizer": str(symbolizer_path) if symbolizer_path else None,
            "rcodesign": str(rcodesign_path) if rcodesign_path else None,
            "xcross_device_rust": str(rust_device_bin) if rust_device_bin.exists() else None,
        },
        "ready_for_usb": usbmux_ok and bool(pmd3_ver),
        "ready_for_device": usbmux_ok and bool(usb_devices),
        "recommendations": recommendations,
    }
