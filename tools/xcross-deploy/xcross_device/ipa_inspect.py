"""Static IPA / .app / .mobileprovision inspection and Mach-O UUID/__TEXT vmaddr parser."""

from __future__ import annotations

import datetime
import io
import plistlib
import struct
import uuid
import zipfile
from pathlib import Path
from typing import IO, Any
from xml.parsers.expat import ExpatError

MH_MAGIC_64 = 0xFEEDFACF
MH_CIGAM_64 = 0xCFFAEDFE
FAT_MAGIC = 0xCAFEBABE
FAT_CIGAM = 0xBEBAFECA
FAT_MAGIC_64 = 0xCAFEBABF
FAT_CIGAM_64 = 0xBFBAFECA

LC_SEGMENT_64 = 0x19
LC_UUID = 0x1B
LC_BUILD_VERSION = 0x32
LC_CODE_SIGNATURE = 0x1D
LC_LOAD_DYLIB = 0xC
LC_RPATH = 0x8000001C
LC_REEXPORT_DYLIB = 0x8000001F
LC_LOAD_UPWARD_DYLIB = 0x80000023
LC_ENCRYPTION_INFO_64 = 0x2C
LC_VERSION_MIN_IPHONEOS = 0x25
_MAX_METADATA = 16 * 1024 * 1024


def parse_mobileprovision_bytes(raw: bytes) -> dict[str, Any]:
    start = raw.find(b"<?xml")
    if start < 0:
        start = raw.find(b"<plist")
    end = raw.find(b"</plist>", start)
    if start < 0 or end < 0:
        raise ValueError("Could not locate embedded XML plist in mobileprovision")
    return plistlib.loads(raw[start : end + len(b"</plist>")])


def _entitlements_flag(stream: IO[bytes], offset: int, size: int) -> bool | None:
    """Read the XML entitlement slot only. A code signature is not verified here."""
    if size < 12:
        return None
    stream.seek(offset)
    header = stream.read(12)
    if len(header) != 12:
        return None
    magic, length, count = struct.unpack(">III", header)
    if magic != 0xFADE0CC0 or not 12 + count * 8 <= length <= size or count > 1024:
        return None
    table = stream.read(count * 8)
    if len(table) != count * 8:
        return None
    slots = [pos for slot, pos in struct.iter_unpack(">II", table) if slot == 5]
    if len(slots) != 1 or not 12 + len(table) <= slots[0] <= length - 8:
        return None
    stream.seek(offset + slots[0])
    blob = stream.read(8)
    if len(blob) != 8:
        return None
    tag, n = struct.unpack(">II", blob)
    if tag != 0xFADE7171 or not 8 < n <= min(length - slots[0], _MAX_METADATA):
        return None
    xml = stream.read(n - 8)
    if len(xml) != n - 8:
        return None
    # Isolate malformed plist data, not I/O failures from the executable or ZIP.
    try:
        claims = plistlib.loads(xml, fmt=plistlib.FMT_XML)
    except (ExpatError, ValueError, LookupError, AttributeError, TypeError, OverflowError):
        return None
    if not isinstance(claims, dict):
        return None
    return claims.get("get-task-allow") is True


def _parse_slice(stream: IO[bytes], offset: int, size: int, signatures: bool) -> dict[str, Any] | None:
    if size < 32:
        return None
    stream.seek(offset)
    magic, cpu, _, filetype, count, nbytes, _, _ = struct.unpack("<8I", stream.read(32))
    if magic != MH_MAGIC_64:
        return None
    if nbytes > min(_MAX_METADATA, size - 32) or count > nbytes // 8:
        raise ValueError("Invalid Mach-O load command table")
    info: dict[str, Any] = {
        "arch": "arm64" if cpu == 0x0100000C else f"0x{cpu:x}",
        "filetype": filetype,
        "uuid": None,
        "text_vmaddr": 0,
        "platform": None,
        "dependencies": [],
        "rpaths": [],
        "dwarf_sections": {},
        "encrypted": False,
        "has_code_signature": False,
        "get_task_allow": None,
    }
    commands = stream.read(nbytes)
    pos = 0
    for _ in range(count):
        if pos + 8 > len(commands):
            raise ValueError("Truncated Mach-O load command")
        cmd, step = struct.unpack_from("<II", commands, pos)
        end = pos + step
        if step < 8 or end > len(commands):
            raise ValueError("Invalid Mach-O load command size")
        if cmd == LC_UUID and step >= 24:
            info["uuid"] = str(uuid.UUID(bytes=commands[pos + 8 : pos + 24])).upper()
        elif cmd == LC_SEGMENT_64 and step >= 72:
            segment = commands[pos + 8 : pos + 24].rstrip(b"\0")
            if segment == b"__TEXT":
                info["text_vmaddr"] = struct.unpack_from("<Q", commands, pos + 24)[0]
                info["text_fileoff"] = struct.unpack_from("<Q", commands, pos + 40)[0]
            elif segment == b"__DWARF":
                nsections = struct.unpack_from("<I", commands, pos + 64)[0]
                if 72 + nsections * 80 > step:
                    raise ValueError("Truncated Mach-O DWARF section table")
                for section in range(pos + 72, pos + 72 + nsections * 80, 80):
                    name, owner, _, length, start = struct.unpack_from("<16s16sQQI", commands, section)
                    name = name.rstrip(b"\0")
                    if name not in (b"__debug_info", b"__debug_line") or owner.rstrip(b"\0") != segment:
                        continue
                    if length and start >= 32 + nbytes and start + length <= size:
                        info["dwarf_sections"][name.decode("ascii")] = length
        elif cmd == LC_BUILD_VERSION and step >= 16:
            platform = struct.unpack_from("<I", commands, pos + 8)[0]
            info["platform"] = {1: "macos", 2: "iphoneos", 7: "iphonesimulator"}.get(platform, str(platform))
        elif cmd == LC_VERSION_MIN_IPHONEOS and step >= 16:
            info["platform"] = "iphoneos"
        elif cmd in (LC_LOAD_DYLIB, LC_REEXPORT_DYLIB, LC_LOAD_UPWARD_DYLIB, LC_RPATH):
            minimum = 12 if cmd == LC_RPATH else 24
            if step < minimum:
                raise ValueError("Truncated Mach-O library command")
            name_at = struct.unpack_from("<I", commands, pos + 8)[0]
            if not minimum <= name_at < step:
                raise ValueError("Invalid embedded library name offset")
            name = commands[pos + name_at : end].split(b"\0", 1)[0].decode("utf-8")
            if name.startswith("@"):
                info["rpaths" if cmd == LC_RPATH else "dependencies"].append(name)
        elif cmd == LC_ENCRYPTION_INFO_64 and step >= 24:
            info["encrypted"] = bool(struct.unpack_from("<I", commands, pos + 16)[0])
        elif cmd == LC_CODE_SIGNATURE and step >= 16:
            start, length = struct.unpack_from("<II", commands, pos + 8)
            if start < 32 + nbytes or length < 12 or start + length > size:
                raise ValueError("Invalid Mach-O code signature range")
            info["has_code_signature"] = True
            if signatures:
                info["get_task_allow"] = _entitlements_flag(stream, offset + start, length)
        pos = end
    return info


def inspect_macho_stream(stream: IO[bytes], size: int, *, signatures: bool = False) -> list[dict[str, Any]]:
    """Read bounded Mach-O headers, including universal binaries and multi-GB dSYM files."""
    if size < 8:
        return []
    stream.seek(0)
    magic, count = struct.unpack(">II", stream.read(8))
    spans = [(0, size)]
    if magic in (FAT_MAGIC, FAT_MAGIC_64):
        arch = struct.Struct(">IIIII" if magic == FAT_MAGIC else ">IIQQII")
        if count > 256 or 8 + arch.size * count > size:
            raise ValueError("Invalid universal Mach-O architecture count")
        spans = []
        for _, _, offset, length, *_ in arch.iter_unpack(stream.read(arch.size * count)):
            if offset < 8 + arch.size * count or offset + length > size:
                raise ValueError("Invalid universal Mach-O slice")
            spans.append((offset, length))
    # A backward seek on a Deflate member may inflate the entire prefix again.
    # Read slices in physical order but preserve the architecture table's order.
    images = {
        (offset, length): _parse_slice(stream, offset, length, signatures)
        for offset, length in sorted(set(spans))
    }
    return [image for span in spans if (image := images[span]) is not None]


def inspect_macho_bytes(data: bytes) -> list[dict[str, Any]]:
    return inspect_macho_stream(io.BytesIO(data), len(data))


def inspect_macho_file(path: Path, *, signatures: bool = False) -> list[dict[str, Any]]:
    with path.open("rb") as stream:
        return inspect_macho_stream(stream, path.stat().st_size, signatures=signatures)


def read_metadata(stream: IO[bytes]) -> bytes:
    data = stream.read(_MAX_METADATA + 1)
    if len(data) > _MAX_METADATA:
        raise ValueError("Oversized Info.plist or provisioning profile")
    return data


def validate_executable_name(name: str) -> None:
    if not isinstance(name, str) or name in ("", ".", "..") or any(x in name for x in "/\\:\0"):
        raise ValueError("Invalid CFBundleExecutable")


def ipa_root(zf: zipfile.ZipFile) -> str:
    names = zf.namelist()
    roots = {
        n.split("/")[1]
        for n in names
        if n.startswith("Payload/") and n.count("/") >= 2 and n.split("/")[1].endswith(".app")
    }
    if len(roots) != 1:
        raise ValueError("Expected exactly one Payload/*.app in the IPA")
    return f"Payload/{roots.pop()}/"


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
            if len(apps) != 1:
                raise ValueError(f"Expected exactly one .app bundle under {target}")
            app_dir = apps[0]
        app_name = app_dir.name
        info_path = app_dir / "Info.plist"
        if info_path.exists():
            with info_path.open("rb") as stream:
                info_plist = plistlib.loads(read_metadata(stream))
        mp = app_dir / "embedded.mobileprovision"
        if mp.exists():
            with mp.open("rb") as stream:
                profile_data = parse_mobileprovision_bytes(read_metadata(stream))
        has_code_signature = (app_dir / "_CodeSignature" / "CodeResources").is_file()
        exe_name = info_plist.get("CFBundleExecutable")
        if exe_name:
            validate_executable_name(exe_name)
            if (app_dir / exe_name).is_file():
                macho_slices = inspect_macho_file(app_dir / exe_name, signatures=True)
    else:
        with zipfile.ZipFile(target, "r") as zf:
            prefix = ipa_root(zf)
            app_name = prefix.split("/")[1]
            names = set(zf.namelist())
            if prefix + "Info.plist" in names:
                with zf.open(prefix + "Info.plist") as stream:
                    info_plist = plistlib.loads(read_metadata(stream))
            if prefix + "embedded.mobileprovision" in names:
                with zf.open(prefix + "embedded.mobileprovision") as stream:
                    profile_data = parse_mobileprovision_bytes(read_metadata(stream))
            has_code_signature = prefix + "_CodeSignature/CodeResources" in names
            exe_name = info_plist.get("CFBundleExecutable")
            if exe_name:
                validate_executable_name(exe_name)
                if prefix + exe_name in names:
                    member = zf.getinfo(prefix + exe_name)
                    with zf.open(member) as stream:
                        macho_slices = inspect_macho_stream(stream, member.file_size, signatures=True)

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
    device_images = [
        s for s in macho_slices if s["arch"] == "arm64" and s["platform"] == "iphoneos" and s["filetype"] == 2
    ]
    binary_debug = None
    if not device_images:
        issues.append("缺少可用于 iPhone 真机的 arm64 主程序，请检查可执行文件和目标平台")
    elif not all(s["has_code_signature"] for s in device_images):
        issues.append("主程序缺少嵌入式代码签名")
    else:
        flags = {s["get_task_allow"] for s in device_images}
        binary_debug = flags.pop() if len(flags) == 1 else None
        if binary_debug is not True:
            warnings.append("未能确认主程序签名允许调试，请核对签名中的 get-task-allow")

    profile_summary: dict[str, Any] | None = None
    if profile_data is None:
        issues.append("缺少 embedded.mobileprovision，无法验证设备授权")
    else:
        exp = profile_data.get("ExpirationDate")
        now = datetime.datetime.now(datetime.timezone.utc)
        expired = False
        if isinstance(exp, datetime.datetime):
            exp_utc = exp if exp.tzinfo else exp.replace(tzinfo=datetime.timezone.utc)
            expired = exp_utc <= now
            if expired:
                issues.append(f"描述文件已过期: {exp_utc.isoformat()}")
        else:
            issues.append("描述文件缺少有效的 ExpirationDate")
        ents = profile_data.get("Entitlements", {})
        get_task_allow = ents.get("get-task-allow") is True
        if not get_task_allow:
            warnings.append("描述文件 get-task-allow=false，无法用 LLDB 附加调试")
            if binary_debug is True:
                issues.append("主程序要求调试权限，描述文件未授权")
        devices = list(profile_data.get("ProvisionedDevices", []))
        provisions_all = bool(profile_data.get("ProvisionsAllDevices", False))
        udid_match: bool | None = None
        if target_udid:
            udid_match = provisions_all or target_udid.replace("-", "").upper() in {
                device.replace("-", "").upper() for device in devices
            }
            if not udid_match:
                issues.append(f"目标设备 UDID ({target_udid}) 不在描述文件 ProvisionedDevices 白名单内")
        app_id_pattern = ents.get("application-identifier", "")
        if app_id_pattern and bundle_id:
            dot_idx = app_id_pattern.find(".")
            if dot_idx > 0:
                suffix = app_id_pattern[dot_idx + 1 :]
                if (
                    suffix != "*"
                    and not (suffix.endswith(".*") and bundle_id.startswith(suffix[:-1]))
                    and suffix != bundle_id
                ):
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
        "binary_get_task_allow": binary_debug,
        "debuggable": not issues
        and binary_debug is True
        and bool(profile_summary and profile_summary["get_task_allow"]),
        "installable": len(issues) == 0,
        "issues": issues,
        "warnings": warnings,
    }
