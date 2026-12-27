"""Async pymobiledevice3 11.x device session, RSD tunnel, and service operations."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import io
import json
import re
import time
from pathlib import Path
from typing import Any

from packaging.version import Version

from .errors import ExitCode, XCrossDeviceError
from .ipa_inspect import inspect_ipa_or_app, parse_mobileprovision_bytes


async def _maybe_await(val: Any) -> Any:
    if inspect.isawaitable(val):
        return await val
    return val


def _map_exception(exc: Exception, fallback_code: int = ExitCode.GENERAL_ERROR) -> XCrossDeviceError:
    if isinstance(exc, XCrossDeviceError):
        return exc
    name = type(exc).__name__
    msg = str(exc) or name
    low = f"{name} {msg}".lower()
    if "connectionrefused" in low or "usbmux" in low and ("27015" in low or "connect" in low or "winerror 10061" in low):
        return XCrossDeviceError(
            f"无法连接 usbmuxd (127.0.0.1:27015): {msg}",
            code=ExitCode.DRIVER_AMDS_ERROR,
            hint="请确认已安装 Apple Devices / iTunes 且 'Apple Mobile Device Service' 服务正在运行。运行 doctor 检查详情。",
        )
    if "nodeviceconnected" in low or "muxexception" in low and "no device" in low:
        return XCrossDeviceError(
            f"未检测到已连接的 iOS 设备: {msg}",
            code=ExitCode.NO_DEVICE,
            hint="请检查 USB 数据线连接并解锁 iPad/iPhone。",
        )
    if "pairing" in low or "trust" in low or "passcode" in low or "developermode" in low or "passwordprotected" in low:
        return XCrossDeviceError(
            f"配对或开发者模式未就绪: {msg}",
            code=ExitCode.PAIR_OR_DEVMODE_ERROR,
            hint="请在 iPad/iPhone 上解锁屏幕、点击「信任此电脑」，并在「设置 → 隐私与安全性 → 开发者模式」中开启开发者模式。",
        )
    if "ddi" in low or "developerimage" in low or "mount" in low or "tunnel" in low or "rsd" in low:
        return XCrossDeviceError(
            f"DDI 镜像或 iOS 17+ RSD 隧道建立失败: {msg}",
            code=ExitCode.DDI_OR_TUNNEL_ERROR,
            hint="请先执行 prepare / mount-ddi（iOS 17+ 首次挂载 Personalized DDI 需要联网访问 Apple TSS）。",
        )
    if "0xe8008015" in low or "0xe8008016" in low or "codesign" in low or "provisioning" in low or "entitlement" in low:
        return XCrossDeviceError(
            f"应用签名或描述文件校验失败: {msg}",
            code=ExitCode.SIGNING_ERROR,
            hint="请先运行 verify-ipa 检查设备 UDID 是否在描述文件白名单内、证书是否有效。",
        )
    return XCrossDeviceError(f"{name}: {msg}", code=fallback_code)


async def open_lockdown(udid: str | None = None, autopair: bool = True):
    from pymobiledevice3.lockdown import create_using_usbmux

    try:
        return await create_using_usbmux(serial=udid, autopair=autopair)
    except Exception as exc:
        raise _map_exception(exc) from exc


@contextlib.asynccontextmanager
async def lockdown_context(udid: str | None = None, autopair: bool = True):
    lc = await open_lockdown(udid=udid, autopair=autopair)
    try:
        yield lc
    finally:
        with contextlib.suppress(Exception):
            await _maybe_await(lc.close())


@contextlib.asynccontextmanager
async def developer_provider_context(udid: str | None = None, force_rsd: bool = False):
    """
    Yield a connected service provider suitable for DVT / debugserver:
    - iOS 17+: automatically opens a no-root PreferredRsdTunnel (UserspaceRsdTunnel on Windows).
    - iOS <=16: uses UsbmuxLockdownClient directly.
    """
    from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel

    lc = await open_lockdown(udid=udid, autopair=True)
    ios_ver = Version(lc.product_version or "0.0")
    actual_udid = lc.udid

    if not force_rsd and ios_ver < Version("17.0"):
        try:
            yield lc, {"transport": "lockdown", "udid": actual_udid, "product_version": str(ios_ver)}
        finally:
            with contextlib.suppress(Exception):
                await _maybe_await(lc.close())
        return

    with contextlib.suppress(Exception):
        await _maybe_await(lc.close())

    try:
        async with PreferredRsdTunnel(serial=actual_udid, autopair=True) as rsd:
            yield rsd, {
                "transport": "rsd_userspace",
                "udid": actual_udid,
                "product_version": str(ios_ver),
                "rsd_address": getattr(rsd.service, "address", None),
            }
    except Exception as exc:
        raise _map_exception(exc, ExitCode.DDI_OR_TUNNEL_ERROR) from exc


async def list_devices() -> list[dict[str, Any]]:
    from pymobiledevice3 import usbmux

    try:
        mux_devices = await usbmux.list_devices()
    except Exception as exc:
        raise _map_exception(exc, ExitCode.DRIVER_AMDS_ERROR) from exc

    results: list[dict[str, Any]] = []
    for dev in mux_devices:
        entry: dict[str, Any] = {
            "udid": dev.serial,
            "connection_type": dev.connection_type,
            "device_id": dev.devid,
        }
        try:
            async with lockdown_context(udid=dev.serial, autopair=False) as lc:
                vals = lc.all_values or {}
                entry.update(
                    {
                        "name": vals.get("DeviceName"),
                        "product_type": vals.get("ProductType"),
                        "product_version": vals.get("ProductVersion"),
                        "build_version": vals.get("BuildVersion"),
                        "cpu_architecture": vals.get("CPUArchitecture"),
                        "ecid": vals.get("UniqueChipID"),
                        "paired": bool(getattr(lc, "paired", False)),
                        "password_protected": vals.get("PasswordProtected"),
                    }
                )
                try:
                    entry["developer_mode_enabled"] = await lc.get_developer_mode_status()
                except Exception:
                    entry["developer_mode_enabled"] = None
        except Exception as exc:
            entry["probe_warning"] = str(exc)
        results.append(entry)
    return results


async def get_device_info(udid: str | None = None) -> dict[str, Any]:
    from pymobiledevice3.services.diagnostics import DiagnosticsService
    from pymobiledevice3.services.mobile_image_mounter import MobileImageMounterService

    async with lockdown_context(udid=udid, autopair=True) as lc:
        vals = dict(lc.all_values or {})
        dev_mode: bool | None = None
        try:
            dev_mode = await lc.get_developer_mode_status()
        except Exception:
            dev_mode = None

        ddi_mounted: bool | None = None
        try:
            async with MobileImageMounterService(lc) as mounter:
                ddi_mounted = await _maybe_await(mounter.is_image_mounted("Personalized")) or await _maybe_await(
                    mounter.is_image_mounted("Developer")
                )
        except Exception:
            ddi_mounted = None

        battery: dict[str, Any] | None = None
        try:
            async with DiagnosticsService(lc) as diag:
                battery = await _maybe_await(diag.get_battery())
        except Exception:
            battery = None

        return {
            "udid": lc.udid,
            "name": vals.get("DeviceName"),
            "device_class": vals.get("DeviceClass"),
            "product_type": vals.get("ProductType"),
            "product_version": vals.get("ProductVersion"),
            "build_version": vals.get("BuildVersion"),
            "cpu_architecture": vals.get("CPUArchitecture"),
            "hardware_model": vals.get("HardwareModel"),
            "ecid": vals.get("UniqueChipID"),
            "serial_number": vals.get("SerialNumber"),
            "wifi_address": vals.get("WiFiAddress"),
            "paired": bool(getattr(lc, "paired", True)),
            "password_protected": vals.get("PasswordProtected"),
            "developer_mode_enabled": dev_mode,
            "ddi_mounted": ddi_mounted,
            "battery": battery,
        }


async def mount_ddi(udid: str | None = None, replace: bool = False) -> dict[str, Any]:
    from pymobiledevice3.services.mobile_image_mounter import (
        MobileImageMounterService,
        auto_mount,
        image_type_for_device,
    )

    async with lockdown_context(udid=udid, autopair=True) as lc:
        img_type = image_type_for_device(lc)
        already = False
        try:
            async with MobileImageMounterService(lc) as mounter:
                already = bool(await _maybe_await(mounter.is_image_mounted(img_type)))
        except Exception:
            already = False

        if already and not replace:
            return {"udid": lc.udid, "image_type": img_type, "status": "already_mounted"}

        try:
            await auto_mount(lc, replace=replace)
            return {"udid": lc.udid, "image_type": img_type, "status": "mounted"}
        except Exception as exc:
            if "already mounted" in str(exc).lower():
                return {"udid": lc.udid, "image_type": img_type, "status": "already_mounted"}
            raise _map_exception(exc, ExitCode.DDI_OR_TUNNEL_ERROR) from exc


async def prepare_device(udid: str | None = None, enable_dev_mode: bool = True, test_tunnel: bool = True) -> dict[str, Any]:
    from pymobiledevice3.services.amfi import AmfiService

    steps: dict[str, Any] = {}
    async with lockdown_context(udid=udid, autopair=True) as lc:
        actual_udid = lc.udid
        steps["device"] = {
            "udid": actual_udid,
            "name": lc.all_values.get("DeviceName"),
            "product_type": lc.all_values.get("ProductType"),
            "product_version": lc.product_version,
        }
        steps["paired"] = True

        # Developer Mode check / reveal / enable
        dev_mode = False
        try:
            dev_mode = bool(await lc.get_developer_mode_status())
        except Exception:
            dev_mode = False
        steps["developer_mode_before"] = dev_mode

        if not dev_mode and enable_dev_mode:
            try:
                async with AmfiService(lc) as amfi:
                    await _maybe_await(amfi.reveal_developer_mode_option_in_ui())
                    try:
                        await _maybe_await(amfi.enable_developer_mode())
                        dev_mode = True
                        steps["developer_mode_action"] = "enabled"
                    except Exception as exc:
                        steps["developer_mode_action"] = f"manual_required: {exc}"
            except Exception as exc:
                steps["developer_mode_action"] = f"amfi_error: {exc}"
        steps["developer_mode_enabled"] = dev_mode

    # Mount DDI
    try:
        steps["ddi"] = await mount_ddi(udid=actual_udid)
    except XCrossDeviceError as exc:
        steps["ddi"] = {"status": "failed", "error": exc.message, "hint": exc.hint}

    # Test RSD tunnel / DVT readiness
    if test_tunnel:
        try:
            async with developer_provider_context(udid=actual_udid) as (_prov, meta):
                steps["tunnel"] = {"ok": True, **meta}
        except XCrossDeviceError as exc:
            steps["tunnel"] = {"ok": False, "error": exc.message, "hint": exc.hint}

    steps["ready"] = bool(steps.get("developer_mode_enabled")) and steps.get("ddi", {}).get("status") in {
        "mounted",
        "already_mounted",
    } and (not test_tunnel or bool(steps.get("tunnel", {}).get("ok")))
    return steps


async def list_apps(udid: str | None = None, user_only: bool = True, filter_text: str | None = None) -> list[dict[str, Any]]:
    from pymobiledevice3.services.installation_proxy import InstallationProxyService

    app_type = "User" if user_only else "Any"
    async with lockdown_context(udid=udid, autopair=True) as lc:
        async with InstallationProxyService(lc) as svc:
            raw = await _maybe_await(svc.get_apps(application_type=app_type))

    items: list[dict[str, Any]] = []
    fl = (filter_text or "").lower()
    for bid, meta in sorted(raw.items()):
        name = meta.get("CFBundleDisplayName") or meta.get("CFBundleName") or ""
        if fl and fl not in bid.lower() and fl not in str(name).lower():
            continue
        items.append(
            {
                "bundle_id": bid,
                "name": name,
                "version": meta.get("CFBundleShortVersionString"),
                "build": meta.get("CFBundleVersion"),
                "type": meta.get("ApplicationType"),
                "path": meta.get("Path"),
                "container": meta.get("Container"),
            }
        )
    return items


async def install_app(
    ipa_path: Path,
    udid: str | None = None,
    verify: bool = True,
    clean: bool = False,
) -> dict[str, Any]:
    from pymobiledevice3.services.installation_proxy import InstallationProxyService

    if not ipa_path.exists():
        raise XCrossDeviceError(f"安装包不存在: {ipa_path}", code=ExitCode.GENERAL_ERROR)

    async with lockdown_context(udid=udid, autopair=True) as lc:
        actual_udid = lc.udid
        inspection: dict[str, Any] | None = None
        if verify:
            inspection = inspect_ipa_or_app(ipa_path, target_udid=actual_udid)
            if not inspection["installable"]:
                raise XCrossDeviceError(
                    "IPA 预检未通过: " + "; ".join(inspection["issues"]),
                    code=ExitCode.SIGNING_ERROR,
                    details=inspection,
                )

        bundle_id = inspection["bundle_id"] if inspection else None
        progress_events: list[dict[str, Any]] = []

        def _handler(pct: Any, *rest: Any) -> None:
            progress_events.append({"percent": pct, "extra": [str(x) for x in rest] if rest else []})

        async with InstallationProxyService(lc) as svc:
            if clean and bundle_id:
                with contextlib.suppress(Exception):
                    await _maybe_await(svc.uninstall(bundle_id))
            try:
                await _maybe_await(svc.install_from_local(str(ipa_path), handler=_handler))
            except Exception as exc:
                raise _map_exception(exc, ExitCode.SIGNING_ERROR) from exc

        return {
            "udid": actual_udid,
            "ipa": str(ipa_path),
            "bundle_id": bundle_id,
            "clean_reinstall": clean,
            "inspection": inspection,
            "installed": True,
        }


async def uninstall_app(bundle_id: str, udid: str | None = None) -> dict[str, Any]:
    from pymobiledevice3.services.installation_proxy import InstallationProxyService

    async with lockdown_context(udid=udid, autopair=True) as lc:
        async with InstallationProxyService(lc) as svc:
            await _maybe_await(svc.uninstall(bundle_id))
        return {"udid": lc.udid, "bundle_id": bundle_id, "uninstalled": True}


async def list_profiles(udid: str | None = None) -> list[dict[str, Any]]:
    from pymobiledevice3.services.misagent import MisagentService

    async with lockdown_context(udid=udid, autopair=True) as lc:
        async with MisagentService(lc) as svc:
            raw_profiles = await _maybe_await(svc.copy_all())

    out: list[dict[str, Any]] = []
    for prof in raw_profiles:
        plist_data = getattr(prof, "plist", None)
        if plist_data is None and isinstance(prof, (bytes, bytearray)):
            plist_data = parse_mobileprovision_bytes(bytes(prof))
        elif plist_data is None and hasattr(prof, "buf"):
            plist_data = parse_mobileprovision_bytes(prof.buf)
        if not isinstance(plist_data, dict):
            continue
        exp = plist_data.get("ExpirationDate")
        out.append(
            {
                "uuid": plist_data.get("UUID"),
                "name": plist_data.get("Name"),
                "team_name": plist_data.get("TeamName"),
                "application_identifier": plist_data.get("Entitlements", {}).get("application-identifier"),
                "expiration_date": exp.isoformat() if hasattr(exp, "isoformat") else str(exp),
                "provisioned_device_count": len(plist_data.get("ProvisionedDevices", [])),
            }
        )
    return out


async def install_profile(profile_path: Path, udid: str | None = None) -> dict[str, Any]:
    from pymobiledevice3.services.misagent import MisagentService

    if not profile_path.exists():
        raise XCrossDeviceError(f"描述文件不存在: {profile_path}", code=ExitCode.GENERAL_ERROR)
    raw = profile_path.read_bytes()
    meta = parse_mobileprovision_bytes(raw)
    async with lockdown_context(udid=udid, autopair=True) as lc:
        async with MisagentService(lc) as svc:
            await _maybe_await(svc.install(io.BytesIO(raw)))
        return {"udid": lc.udid, "uuid": meta.get("UUID"), "name": meta.get("Name"), "installed": True}


async def remove_profile(profile_uuid: str, udid: str | None = None) -> dict[str, Any]:
    from pymobiledevice3.services.misagent import MisagentService

    async with lockdown_context(udid=udid, autopair=True) as lc:
        async with MisagentService(lc) as svc:
            await _maybe_await(svc.remove(profile_uuid))
        return {"udid": lc.udid, "uuid": profile_uuid, "removed": True}


async def list_processes(udid: str | None = None, filter_text: str | None = None) -> list[dict[str, Any]]:
    from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfo
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider

    fl = (filter_text or "").lower()
    async with developer_provider_context(udid=udid) as (prov, _meta):
        async with DvtProvider(prov) as dvt:
            async with DeviceInfo(dvt) as di:
                procs = await di.proclist()
    result: list[dict[str, Any]] = []
    for p in procs:
        name = str(p.get("name", ""))
        real_app = str(p.get("realAppName", ""))
        if fl and fl not in name.lower() and fl not in real_app.lower():
            continue
        result.append(
            {
                "pid": p.get("pid"),
                "name": name,
                "is_application": p.get("isApplication"),
                "real_app_name": real_app,
                "start_date": str(p.get("startDate")) if p.get("startDate") else None,
            }
        )
    return result


async def kill_process(target: str, udid: str | None = None) -> dict[str, Any]:
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl

    async with developer_provider_context(udid=udid) as (prov, meta):
        async with DvtProvider(prov) as dvt:
            async with ProcessControl(dvt) as pc:
                if target.isdigit():
                    pid = int(target)
                else:
                    pid = await pc.process_identifier_for_bundle_identifier(target)
                    if not pid:
                        return {"udid": meta["udid"], "target": target, "pid": 0, "killed": False, "note": "进程未在运行"}
                await pc.kill(pid)
                return {"udid": meta["udid"], "target": target, "pid": pid, "killed": True}


async def launch_app(
    bundle_id: str,
    udid: str | None = None,
    arguments: list[str] | None = None,
    env: dict[str, str] | None = None,
    kill_existing: bool = True,
    wait_for_debugger: bool = False,
    disable_memory_limit: bool = False,
    console: bool = False,
    duration: float = 0.0,
    console_out: Path | None = None,
) -> dict[str, Any]:
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl

    console_lines: list[str] = []
    async with developer_provider_context(udid=udid) as (prov, meta):
        async with DvtProvider(prov) as dvt:
            async with ProcessControl(dvt) as pc:
                pid = await pc.launch(
                    bundle_id=bundle_id,
                    arguments=arguments or [],
                    kill_existing=kill_existing,
                    start_suspended=wait_for_debugger,
                    environment=env or {},
                )
                mem_waived = False
                if disable_memory_limit:
                    with contextlib.suppress(Exception):
                        await pc.disable_memory_limit_for_pid(pid)
                        mem_waived = True

                if console:
                    deadline = (time.monotonic() + duration) if duration > 0 else None

                    async def _drain() -> None:
                        async for evt in pc:
                            if evt.pid == pid or pid == 0:
                                line = evt.message.rstrip("\r\n")
                                console_lines.append(line)
                                if console_out:
                                    with open(console_out, "a", encoding="utf-8", errors="replace") as f:
                                        f.write(line + "\n")
                                else:
                                    print(line, flush=True)
                            if deadline is not None and time.monotonic() >= deadline:
                                break

                    if deadline is not None:
                        with contextlib.suppress(asyncio.TimeoutError):
                            await asyncio.wait_for(_drain(), timeout=duration)
                    else:
                        with contextlib.suppress(KeyboardInterrupt, asyncio.CancelledError):
                            await _drain()

                return {
                    "udid": meta["udid"],
                    "transport": meta["transport"],
                    "bundle_id": bundle_id,
                    "pid": pid,
                    "wait_for_debugger": wait_for_debugger,
                    "memory_limit_disabled": mem_waived,
                    "console_line_count": len(console_lines),
                }


async def capture_screenshot(
    out_path: Path,
    udid: str | None = None,
    max_dim: int = 0,
    thumb_path: Path | None = None,
) -> dict[str, Any]:
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot as DvtScreenshot
    from pymobiledevice3.services.screenshot import ScreenshotService

    png_bytes: bytes | None = None
    method = "dvt"
    try:
        async with developer_provider_context(udid=udid) as (prov, meta):
            async with DvtProvider(prov) as dvt:
                async with DvtScreenshot(dvt) as sc:
                    png_bytes = await sc.get_screenshot()
            actual_udid = meta["udid"]
    except Exception:
        # Fallback to legacy screenshotr
        method = "screenshotr"
        async with lockdown_context(udid=udid, autopair=True) as lc:
            actual_udid = lc.udid
            async with ScreenshotService(lc) as sc:
                png_bytes = await _maybe_await(sc.take_screenshot())

    if not png_bytes:
        raise XCrossDeviceError("截图返回空数据", code=ExitCode.DDI_OR_TUNNEL_ERROR)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(png_bytes)

    width = height = None
    saved_thumb: str | None = None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(png_bytes)) as img:
            width, height = img.size
            if max_dim and max(width, height) > max_dim:
                t_out = thumb_path or out_path.with_name(f"{out_path.stem}_thumb.png")
                img_copy = img.copy()
                img_copy.thumbnail((max_dim, max_dim))
                img_copy.save(t_out, format="PNG", optimize=True)
                saved_thumb = str(t_out)
    except Exception:
        pass

    return {
        "udid": actual_udid,
        "method": method,
        "path": str(out_path),
        "bytes": len(png_bytes),
        "width": width,
        "height": height,
        "thumbnail": saved_thumb,
    }


async def collect_syslog(
    udid: str | None = None,
    process: str | None = None,
    match: str | None = None,
    exclude: str | None = None,
    duration: float = 10.0,
    until_pattern: str | None = None,
    max_lines: int = 5000,
    out_path: Path | None = None,
    as_jsonl: bool = True,
    echo: bool = False,
) -> dict[str, Any]:
    from pymobiledevice3.services.os_trace import OsTraceService

    proc_l = (process or "").lower()
    match_re = re.compile(match, re.IGNORECASE) if match else None
    excl_re = re.compile(exclude, re.IGNORECASE) if exclude else None
    until_re = re.compile(until_pattern, re.IGNORECASE) if until_pattern else None

    records: list[dict[str, Any]] = []
    matched_until = False
    start_t = time.monotonic()

    out_fh = None
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_fh = open(out_path, "w", encoding="utf-8", errors="replace")

    try:
        async with lockdown_context(udid=udid, autopair=True) as lc:
            actual_udid = lc.udid
            async with OsTraceService(lc) as svc:

                async def _consume() -> None:
                    nonlocal matched_until
                    async for entry in svc.syslog():
                        img_name = getattr(entry, "filename", "") or ""
                        proc_name = Path(img_name).name if img_name else ""
                        msg = getattr(entry, "message", "") or ""
                        label = getattr(entry, "label", None)
                        subsystem = getattr(label, "subsystem", "") if label else ""
                        category = getattr(label, "category", "") if label else ""
                        level_obj = getattr(entry, "level", None)
                        level = getattr(level_obj, "name", str(level_obj)) if level_obj is not None else "INFO"

                        if proc_l and proc_l not in proc_name.lower() and proc_l not in img_name.lower():
                            continue
                        if match_re and not match_re.search(msg) and not match_re.search(subsystem):
                            continue
                        if excl_re and excl_re.search(msg):
                            continue

                        rec = {
                            "timestamp": str(getattr(entry, "timestamp", "")),
                            "pid": getattr(entry, "pid", 0),
                            "process": proc_name,
                            "level": level,
                            "subsystem": subsystem,
                            "category": category,
                            "message": msg,
                        }
                        records.append(rec)
                        if out_fh:
                            if as_jsonl:
                                out_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            else:
                                out_fh.write(f"[{rec['timestamp']}] [{rec['process']}({rec['pid']})] [{rec['level']}] {msg}\n")
                            out_fh.flush()
                        if echo:
                            print(f"[{rec['process']}({rec['pid']})] [{rec['level']}] {msg}", flush=True)
                        if until_re and until_re.search(msg):
                            matched_until = True
                            break
                        if len(records) >= max_lines:
                            break
                        if duration > 0 and (time.monotonic() - start_t) >= duration:
                            break

                if duration > 0:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(_consume(), timeout=duration)
                else:
                    with contextlib.suppress(KeyboardInterrupt, asyncio.CancelledError):
                        await _consume()
    finally:
        if out_fh:
            out_fh.close()

    return {
        "udid": actual_udid,
        "count": len(records),
        "elapsed_sec": round(time.monotonic() - start_t, 2),
        "matched_until": matched_until,
        "out_path": str(out_path) if out_path else None,
        "sample_tail": records[-20:],
    }


async def sandbox_ls(
    bundle_id: str,
    remote_path: str = "/",
    udid: str | None = None,
    documents_only: bool = False,
) -> dict[str, Any]:
    from pymobiledevice3.services.house_arrest import HouseArrestService

    async with lockdown_context(udid=udid, autopair=True) as lc:
        svc = await HouseArrestService.create(lc, bundle_id=bundle_id, documents_only=documents_only)
        try:
            entries = await _maybe_await(svc.listdir(remote_path))
            items: list[dict[str, Any]] = []
            for name in sorted(entries):
                if name in {".", ".."}:
                    continue
                full = f"{remote_path.rstrip('/')}/{name}" if remote_path != "/" else f"/{name}"
                st: dict[str, Any] = {}
                with contextlib.suppress(Exception):
                    st = await _maybe_await(svc.stat(full)) or {}
                items.append(
                    {
                        "name": name,
                        "path": full,
                        "is_dir": st.get("st_ifmt") == "S_IFDIR",
                        "size": st.get("st_size"),
                    }
                )
            return {"udid": lc.udid, "bundle_id": bundle_id, "path": remote_path, "entries": items}
        finally:
            with contextlib.suppress(Exception):
                await svc.aclose()


async def sandbox_pull(
    bundle_id: str,
    remote_path: str,
    local_dir: Path,
    udid: str | None = None,
    documents_only: bool = False,
) -> dict[str, Any]:
    from pymobiledevice3.services.house_arrest import HouseArrestService

    local_dir.mkdir(parents=True, exist_ok=True)
    async with lockdown_context(udid=udid, autopair=True) as lc:
        svc = await HouseArrestService.create(lc, bundle_id=bundle_id, documents_only=documents_only)
        try:
            await _maybe_await(svc.pull(remote_path, str(local_dir), ignore_errors=True, progress_bar=False))
            pulled = [str(p) for p in local_dir.rglob("*") if p.is_file()]
            return {
                "udid": lc.udid,
                "bundle_id": bundle_id,
                "remote_path": remote_path,
                "local_dir": str(local_dir),
                "file_count": len(pulled),
                "files": pulled[:100],
            }
        finally:
            with contextlib.suppress(Exception):
                await svc.aclose()


async def sandbox_push(
    bundle_id: str,
    local_path: Path,
    remote_path: str,
    udid: str | None = None,
    documents_only: bool = False,
) -> dict[str, Any]:
    from pymobiledevice3.services.house_arrest import HouseArrestService

    if not local_path.exists():
        raise XCrossDeviceError(f"本地文件/目录不存在: {local_path}", code=ExitCode.GENERAL_ERROR)
    async with lockdown_context(udid=udid, autopair=True) as lc:
        svc = await HouseArrestService.create(lc, bundle_id=bundle_id, documents_only=documents_only)
        try:
            await _maybe_await(svc.push(str(local_path), remote_path, progress_bar=False))
            return {
                "udid": lc.udid,
                "bundle_id": bundle_id,
                "local_path": str(local_path),
                "remote_path": remote_path,
                "pushed": True,
            }
        finally:
            with contextlib.suppress(Exception):
                await svc.aclose()


async def crash_list(udid: str | None = None, filter_text: str | None = None) -> list[str]:
    from pymobiledevice3.services.crash_reports import CrashReportsManager

    fl = (filter_text or "").lower()
    async with lockdown_context(udid=udid, autopair=True) as lc:
        mgr = CrashReportsManager(lc)
        try:
            files = await mgr.ls(path="/", depth=2)
        finally:
            with contextlib.suppress(Exception):
                await mgr.aclose()
    filtered = [f for f in sorted(files) if (not fl or fl in f.lower())]
    return filtered


async def crash_pull(
    out_dir: Path,
    udid: str | None = None,
    match: str | None = None,
    erase: bool = False,
    entry: str = "/",
) -> dict[str, Any]:
    from pymobiledevice3.services.crash_reports import CrashReportsManager

    out_dir.mkdir(parents=True, exist_ok=True)
    async with lockdown_context(udid=udid, autopair=True) as lc:
        actual_udid = lc.udid
        mgr = CrashReportsManager(lc)
        try:
            await mgr.pull(str(out_dir), entry=entry, erase=erase, match=match, progress_bar=False)
        finally:
            with contextlib.suppress(Exception):
                await mgr.aclose()
    pulled = sorted(str(p) for p in out_dir.rglob("*") if p.is_file())
    return {"udid": actual_udid, "out_dir": str(out_dir), "count": len(pulled), "files": pulled}


async def crash_clear(udid: str | None = None, match: str | None = None) -> dict[str, Any]:
    from pymobiledevice3.services.crash_reports import CrashReportsManager

    async with lockdown_context(udid=udid, autopair=True) as lc:
        actual_udid = lc.udid
        mgr = CrashReportsManager(lc)
        try:
            await mgr.clear(path="/", match=match)
        finally:
            with contextlib.suppress(Exception):
                await mgr.aclose()
    return {"udid": actual_udid, "cleared": True, "match": match}


async def sample_perf(
    udid: str | None = None,
    process: str | None = None,
    pid: int | None = None,
    duration: float = 5.0,
    interval_ms: int = 1000,
) -> dict[str, Any]:
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    from pymobiledevice3.services.dvt.instruments.sysmontap import Sysmontap

    proc_l = (process or "").lower()
    samples: list[dict[str, Any]] = []
    start_t = time.monotonic()

    async with developer_provider_context(udid=udid) as (prov, meta):
        async with DvtProvider(prov) as dvt:
            tap = await Sysmontap.create(dvt, interval=interval_ms)
            async with tap:

                async def _collect() -> None:
                    async for procs in tap.iter_processes():
                        ts = round(time.monotonic() - start_t, 2)
                        matched: list[dict[str, Any]] = []
                        for p in procs:
                            p_pid = p.get("pid")
                            p_name = str(p.get("name") or "")
                            if pid is not None and p_pid != pid:
                                continue
                            if proc_l and proc_l not in p_name.lower():
                                continue
                            matched.append(
                                {
                                    "pid": p_pid,
                                    "name": p_name,
                                    "cpu_usage": p.get("cpuUsage"),
                                    "phys_footprint_mb": round((p.get("physFootprint") or 0) / (1024 * 1024), 2),
                                    "mem_resident_mb": round((p.get("memResidentSize") or 0) / (1024 * 1024), 2),
                                    "threads": p.get("threadCount"),
                                }
                            )
                        if not proc_l and pid is None:
                            matched.sort(key=lambda x: x.get("phys_footprint_mb") or 0, reverse=True)
                            matched = matched[:15]
                        samples.append({"t_sec": ts, "processes": matched})
                        if duration > 0 and (time.monotonic() - start_t) >= duration:
                            break

                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(_collect(), timeout=max(duration + 2.0, 3.0))

    peak_mem = 0.0
    peak_cpu = 0.0
    for s in samples:
        for p in s["processes"]:
            peak_mem = max(peak_mem, float(p.get("phys_footprint_mb") or 0.0))
            peak_cpu = max(peak_cpu, float(p.get("cpu_usage") or 0.0))

    return {
        "udid": meta["udid"],
        "sample_count": len(samples),
        "peak_phys_footprint_mb": round(peak_mem, 2),
        "peak_cpu_usage": round(peak_cpu, 2),
        "samples": samples,
    }


async def diagnostics_action(action: str, udid: str | None = None) -> dict[str, Any]:
    from pymobiledevice3.services.diagnostics import DiagnosticsService

    async with lockdown_context(udid=udid, autopair=True) as lc:
        actual_udid = lc.udid
        async with DiagnosticsService(lc) as diag:
            if action == "battery":
                return {"udid": actual_udid, "battery": await _maybe_await(diag.get_battery())}
            if action == "info":
                return {
                    "udid": actual_udid,
                    "battery": await _maybe_await(diag.get_battery()),
                    "info": await _maybe_await(diag.info()),
                }
            if action == "restart":
                await _maybe_await(diag.restart())
                return {"udid": actual_udid, "restarted": True}
            raise XCrossDeviceError(f"不支持的 diagnostics 动作: {action}")
