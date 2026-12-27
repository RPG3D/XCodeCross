"""Static IPA / .app / .mobileprovision inspection and Mach-O UUID/__TEXT vmaddr parser."""

from __future__ import annotations

import datetime
import plistlib
import struct
import uuid
import zipfile
from pathlib import Path
from typing import Any

MH_MAGIC_64 = 0xFEEDFACF
MH_CIGAM_64 = 0xCFFAEDFE
FAT_MAGIC = 0xCAFEBABE
FAT_CIGAM = 0xBEBAFECA
FAT_MAGIC_64 = 0xCAFEBABF
FAT_CIGAM_64 = 0xBFBAFECA

LC_SEGMENT_64 = 0x19
LC_UUID = 0x1B
LC_BUILD_VERSION = 0x32


def parse_mobileprovision_bytes(raw: bytes) -> dict[str, Any]:
    start = raw.find(b"<?xml")
    if start < 0:
        start = raw.find(b"<plist")
    end = raw.find(b"</plist>", start)
    if start < 0 or end < 0:
        raise ValueError("Could not locate embedded XML plist in mobileprovision")
    return plistlib.loads(raw[start : end + len(b"</plist>")])


def _parse_macho64_slice(data: bytes, offset: int = 0) -> dict[str, Any] | None:
    if offset + 32 > len(data):
        return None
    magic = struct.unpack_from("<I", data, offset)[0]
    if magic != MH_MAGIC_64:
        return None
    cputype, cpusubtype, filetype, ncmds, sizeofcmds, flags, _reserved = struct.unpack_from(
        "<iiiiIII", data, offset + 4
    )
    info: dict[str, Any] = {
        "arch": "arm64" if cputype == 0x0100000C else f"0x{cputype:x}",
        "filetype": filetype,
        "uuid": None,
        "text_vmaddr": 0,
        "platform": None,
    }
    pos = offset + 32
    for _ in range(ncmds):
        if pos + 8 > len(data):
            break
        cmd, cmdsize = struct.unpack_from("<II", data, pos)
        if cmdsize < 8 or pos + cmdsize > len(data):
            break
        if cmd == LC_UUID and cmdsize >= 24:
            raw_uuid = data[pos + 8 : pos + 24]
            info["uuid"] = str(uuid.UUID(bytes=raw_uuid)).upper()
        elif cmd == LC_SEGMENT_64 and cmdsize >= 56:
            segname = data[pos + 8 : pos + 24].split(b"\x00", 1)[0].decode("ascii", errors="ignore")
            if segname == "__TEXT":
                vmaddr = struct.unpack_from("<Q", data, pos + 24)[0]
                info["text_vmaddr"] = vmaddr
        elif cmd == LC_BUILD_VERSION and cmdsize >= 16:
            plat = struct.unpack_from("<I", data, pos + 8)[0]
            info["platform"] = {1: "macos", 2: "iphoneos", 7: "iphonesimulator"}.get(plat, str(plat))
        pos += cmdsize
    return info


def inspect_macho_bytes(data: bytes) -> list[dict[str, Any]]:
    if len(data) < 8:
        return []
    magic_be = struct.unpack_from(">I", data, 0)[0]
    if magic_be == FAT_MAGIC:
        nfat = struct.unpack_from(">I", data, 4)[0]
        slices: list[dict[str, Any]] = []
        pos = 8
        for _ in range(nfat):
            if pos + 20 > len(data):
                break
            _cputype, _cpusub, off, _size, _align = struct.unpack_from(">IIIII", data, pos)
            sl = _parse_macho64_slice(data, off)
            if sl:
                slices.append(sl)
            pos += 20
        return slices
    if magic_be == FAT_MAGIC_64:
        nfat = struct.unpack_from(">I", data, 4)[0]
        slices = []
        pos = 8
        for _ in range(nfat):
            if pos + 32 > len(data):
                break
            _cputype, _cpusub, off, _size, _align, _res = struct.unpack_from(">IIQQII", data, pos)
            sl = _parse_macho64_slice(data, off)
            if sl:
                slices.append(sl)
            pos += 32
        return slices
    sl = _parse_macho64_slice(data, 0)
    return [sl] if sl else []


def inspect_macho_file(path: Path) -> list[dict[str, Any]]:
    return inspect_macho_bytes(path.read_bytes())


def inspect_ipa_or_app(target: Path, target_udid: str | None = None) -> dict[str, Any]:
    if not target.exists():
        raise FileNotFoundError(f"Package not found: {target}")

    info_plist: dict[str, Any] = {}
    profile_data: dict[str, Any] | None = None
    has_code_signature = False
    macho_slices: list[dict[str, Any]] = []
    app_name = ""

    if target.is_dir():
        app_dir = target
        if not app_dir.name.endswith(".app"):
            apps = list(app_dir.glob("Payload/*.app")) or list(app_dir.glob("*.app"))
            if not apps:
                raise ValueError(f"No .app bundle found under {target}")
            app_dir = apps[0]
        app_name = app_dir.name
        info_path = app_dir / "Info.plist"
        if info_path.exists():
            info_plist = plistlib.loads(info_path.read_bytes())
        mp = app_dir / "embedded.mobileprovision"
        if mp.exists():
            profile_data = parse_mobileprovision_bytes(mp.read_bytes())
        has_code_signature = (app_dir / "_CodeSignature" / "CodeResources").exists()
        exe_name = info_plist.get("CFBundleExecutable")
        if exe_name and (app_dir / exe_name).exists():
            macho_slices = inspect_macho_file(app_dir / exe_name)
    else:
        with zipfile.ZipFile(target, "r") as zf:
            names = zf.namelist()
            app_prefixes = sorted({n.split("/", 2)[1] for n in names if n.startswith("Payload/") and ".app/" in n})
            if not app_prefixes:
                raise ValueError(f"Invalid IPA (missing Payload/*.app/): {target}")
            app_name = app_prefixes[0]
            prefix = f"Payload/{app_name}/"
            if f"{prefix}Info.plist" in names:
                info_plist = plistlib.loads(zf.read(f"{prefix}Info.plist"))
            if f"{prefix}embedded.mobileprovision" in names:
                profile_data = parse_mobileprovision_bytes(zf.read(f"{prefix}embedded.mobileprovision"))
            has_code_signature = f"{prefix}_CodeSignature/CodeResources" in names
            exe_name = info_plist.get("CFBundleExecutable")
            if exe_name and f"{prefix}{exe_name}" in names:
                macho_slices = inspect_macho_bytes(zf.read(f"{prefix}{exe_name}"))

    bundle_id = info_plist.get("CFBundleIdentifier", "")
    executable = info_plist.get("CFBundleExecutable", "")
    min_os = info_plist.get("MinimumOSVersion", "")
    version = info_plist.get("CFBundleShortVersionString", "")
    build = info_plist.get("CFBundleVersion", "")
    platforms = info_plist.get("CFBundleSupportedPlatforms", [])

    issues: list[str] = []
    warnings: list[str] = []

    if not bundle_id:
        issues.append("Info.plist 缺少 CFBundleIdentifier")
    if not executable:
        issues.append("Info.plist 缺少 CFBundleExecutable")
    if not has_code_signature:
        issues.append("缺少 _CodeSignature/CodeResources（未签名包无法安装到真机）")
    if macho_slices:
        plats = {s.get("platform") for s in macho_slices}
        if "iphonesimulator" in plats and "iphoneos" not in plats:
            issues.append("主二进制为 iphonesimulator 切片，无法安装到 iOS 真机")

    profile_summary: dict[str, Any] | None = None
    if profile_data is None:
        issues.append("缺少 embedded.mobileprovision（Ad-Hoc 签名包无法安装到未越狱真机）")
    else:
        exp = profile_data.get("ExpirationDate")
        now = datetime.datetime.now(datetime.timezone.utc)
        expired = False
        if isinstance(exp, datetime.datetime):
            exp_utc = exp if exp.tzinfo else exp.replace(tzinfo=datetime.timezone.utc)
            expired = exp_utc < now
            if expired:
                issues.append(f"描述文件已过期: {exp_utc.isoformat()}")
        ents = profile_data.get("Entitlements", {})
        get_task_allow = bool(ents.get("get-task-allow", False))
        if not get_task_allow:
            warnings.append("get-task-allow=false：允许安装但无法用 debugserver/LLDB 附加调试")
        devices = list(profile_data.get("ProvisionedDevices", []))
        provisions_all = bool(profile_data.get("ProvisionsAllDevices", False))
        udid_match: bool | None = None
        if target_udid:
            udid_match = provisions_all or (target_udid in devices)
            if not udid_match:
                issues.append(f"目标设备 UDID ({target_udid}) 不在描述文件 ProvisionedDevices 白名单内")
        app_id_pattern = ents.get("application-identifier", "")
        if app_id_pattern and bundle_id:
            dot_idx = app_id_pattern.find(".")
            if dot_idx > 0:
                suffix = app_id_pattern[dot_idx + 1 :]
                if suffix != "*" and not (
                    suffix.endswith(".*") and bundle_id.startswith(suffix[:-1])
                ) and suffix != bundle_id:
                    issues.append(
                        f"Bundle ID ({bundle_id}) 与描述文件 application-identifier ({app_id_pattern}) 不匹配"
                    )
        profile_summary = {
            "name": profile_data.get("Name"),
            "uuid": profile_data.get("UUID"),
            "team_name": profile_data.get("TeamName"),
            "team_identifier": profile_data.get("TeamIdentifier", []),
            "application_identifier": app_id_pattern,
            "get_task_allow": get_task_allow,
            "provisions_all_devices": provisions_all,
            "provisioned_device_count": len(devices),
            "provisioned_devices": devices,
            "expiration_date": exp.isoformat() if isinstance(exp, datetime.datetime) else str(exp),
            "expired": expired,
            "target_udid_matched": udid_match,
        }

    return {
        "path": str(target),
        "app_name": app_name,
        "bundle_id": bundle_id,
        "executable": executable,
        "version": version,
        "build": build,
        "minimum_os_version": min_os,
        "supported_platforms": platforms,
        "has_code_signature": has_code_signature,
        "macho": macho_slices,
        "profile": profile_summary,
        "installable": len(issues) == 0,
        "issues": issues,
        "warnings": warnings,
    }
