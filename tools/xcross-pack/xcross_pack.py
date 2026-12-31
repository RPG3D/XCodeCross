#!/usr/bin/env python3
"""
XCodeCross Universal Apple Packager, Nested Signer, DMG & Notarization Driver (Native Windows)

Unified packaging pipeline for BOTH iOS and macOS targets with ZERO hardcoded Xcode versions:
  - Reads DTXcode / DTXcodeBuild / DTSDKName / DTSDKBuild / DTPlatformVersion dynamically
    from the active versioned Xcode Profile (profiles/xcode-<ver>/profile.json).
  - Auto-detects target platform (iphoneos / iphonesimulator / macosx) from thin OR Universal
    (Fat) Mach-O LC_BUILD_VERSION.
  - iOS / iOS Simulator:
      Payload/<App>.app + binary Info.plist + .xcframework slice embedding + CMS mobileprovision
      entitlements extraction (wildcard TEAMID.* -> concrete bundle ID) + inside-out rcodesign
      signing + streaming .ipa ZIP with POSIX 0755/0644 permissions.
  - macOS (arm64 / x86_64 / Universal):
      <App>.app/Contents/{MacOS,Info.plist,PkgInfo,Resources,Frameworks,PlugIns} + native .icns
      generation + .xcframework macOS slice embedding + inside-out rcodesign signing with
      Hardened Runtime (--hardened-runtime) + pure-Windows HFS+/UDIF UDZO .dmg creation &
      outer .dmg signing + optional Apple Notary submission & stapling (--notarize).
"""

from __future__ import annotations

import argparse
import json
import mmap
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

# Allow importing shared xcross_core & sibling pack helpers regardless of cwd
_PACK_DIR = Path(__file__).resolve().parent
_TOOLS_DIR = _PACK_DIR.parent
for _p in (str(_TOOLS_DIR), str(_PACK_DIR), str(_TOOLS_DIR / "xcross-deploy")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from xcross_device.ipa_inspect import inspect_macho_file  # noqa: E402
from xcross_core.profile import XcodeProfile, load_profile, normalize_platform_key  # noqa: E402
from xcross_dmg import create_udzo_dmg_from_dir  # noqa: E402
from xcross_icns import generate_icns  # noqa: E402

MACH_O_MAGICS = {
    b"\xfe\xed\xfa\xce",  # MH_MAGIC
    b"\xce\xfa\xed\xfe",  # MH_CIGAM
    b"\xfe\xed\xfa\xcf",  # MH_MAGIC_64
    b"\xcf\xfa\xed\xfe",  # MH_CIGAM_64
    b"\xca\xfe\xba\xbe",  # FAT_MAGIC
    b"\xbe\xba\xfe\xca",  # FAT_CIGAM
    b"\xca\xfe\xba\xbf",  # FAT_MAGIC_64
    b"\xbf\xba\xfe\xca",  # FAT_CIGAM_64
}

STORED_EXTENSIONS = {
    ".pak", ".ucas", ".utoc", ".metallib", ".car", ".png", ".jpg", ".jpeg", ".mp4", ".m4a", ".zip"
}


def is_macho_file(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            hdr = f.read(4)
        return hdr in MACH_O_MAGICS
    except OSError:
        return False


def ios_executable(path: Path) -> Path:
    """The kernel must map the executable header in __TEXT, relative to each slice."""
    def executable_slices(binary):
        return [s for s in inspect_macho_file(binary) if s["filetype"] == 2]

    images = executable_slices(path)
    if all(s.get("text_fileoff") == 0 for s in images):
        return path

    # Older UBT builds also emitted a broken .stripped file. Only use the
    # original when its LC_UUID confirms that it is the same linked build.
    linked = path.with_suffix("")
    if path.suffix == ".stripped" and linked.is_file():
        original = executable_slices(linked)
        ids = [(s["arch"], s["uuid"]) for s in images]
        if (all(uid for _, uid in ids) and ids == [(s["arch"], s["uuid"]) for s in original]
                and all(s.get("text_fileoff") == 0 for s in original)):
            print(f"[pack] Invalid __TEXT offset after strip. Using matching linked executable: {linked}")
            return linked
    raise ValueError(f"{path}: __TEXT must start at file offset 0 (iOS EBADMACHO). Use the linked executable.")


def uses_ue_scene_delegate(binary: Path) -> bool:
    # UE's Objective-C class names survive symbol stripping. Older UE versions
    # start the game thread in the app delegate and must not opt into scenes.
    with binary.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as image:
        return all(image.find(name) >= 0 for name in (b"\0IOSAppDelegate\0", b"\0IOSSceneDelegate\0"))


def find_rcodesign(explicit: Path | None) -> Path:
    if explicit and explicit.exists():
        return explicit
    env_p = os.environ.get("XCROSS_RCODESIGN")
    if env_p and Path(env_p).exists():
        return Path(env_p)
    repo_root = Path(__file__).resolve().parents[2]
    candidates = list((repo_root / "toolchain" / "rcodesign").rglob("rcodesign.exe"))
    if candidates:
        return candidates[0]
    which = shutil.which("rcodesign")
    if which:
        return Path(which)
    raise FileNotFoundError("rcodesign.exe not found. Set XCROSS_RCODESIGN or pass --rcodesign.")


def _inspect_thin_macho_platform(data: bytes, base: int = 0) -> str | None:
    if base + 32 > len(data):
        return None
    magic = struct.unpack_from("<I", data, base)[0]
    if magic == 0xFEEDFACF:  # MH_MAGIC_64
        ncmds = struct.unpack_from("<I", data, base + 16)[0]
        off = base + 32
        for _ in range(ncmds):
            if off + 8 > len(data):
                break
            cmd, cmdsize = struct.unpack_from("<II", data, off)
            if cmd == 0x32 and off + 12 <= len(data):  # LC_BUILD_VERSION
                plat = struct.unpack_from("<I", data, off + 8)[0]
                if plat == 1:  # PLATFORM_MACOS
                    return "macosx"
                if plat == 2:  # PLATFORM_IOS
                    return "iphoneos"
                if plat == 7:  # PLATFORM_IOSSIMULATOR
                    return "iphonesimulator"
            elif cmd == 0x24:  # LC_VERSION_MIN_MACOSX
                return "macosx"
            elif cmd == 0x25:  # LC_VERSION_MIN_IPHONEOS
                return "iphoneos"
            if cmdsize <= 0:
                break
            off += cmdsize
    return None


def detect_macho_platform(path: Path) -> str:
    """Inspect thin or Fat/Universal Mach-O LC_BUILD_VERSION to detect macosx / iphoneos / iphonesimulator."""
    try:
        data = path.read_bytes()
        if len(data) < 32:
            return "iphoneos"
        magic_be = struct.unpack_from(">I", data, 0)[0]
        if magic_be == 0xCAFEBABE:  # FAT_MAGIC
            nfat = struct.unpack_from(">I", data, 4)[0]
            for idx in range(nfat):
                entry_off = 8 + idx * 20
                if entry_off + 20 > len(data):
                    break
                slice_off = struct.unpack_from(">I", data, entry_off + 8)[0]
                detected = _inspect_thin_macho_platform(data, slice_off)
                if detected:
                    return detected
        elif magic_be == 0xCAFEBABF:  # FAT_MAGIC_64
            nfat = struct.unpack_from(">I", data, 4)[0]
            for idx in range(nfat):
                entry_off = 8 + idx * 32
                if entry_off + 32 > len(data):
                    break
                slice_off = struct.unpack_from(">Q", data, entry_off + 8)[0]
                detected = _inspect_thin_macho_platform(data, slice_off)
                if detected:
                    return detected
        else:
            detected = _inspect_thin_macho_platform(data, 0)
            if detected:
                return detected
    except OSError:
        pass
    return "iphoneos"


def parse_mobileprovision(profile_path: Path) -> dict[str, Any]:
    """Extract embedded XML plist from a DER/CMS .mobileprovision without needing openssl."""
    raw = profile_path.read_bytes()
    start = raw.find(b"<?xml")
    if start < 0:
        start = raw.find(b"<plist")
    end = raw.find(b"</plist>", start)
    if start < 0 or end < 0:
        raise ValueError(f"Could not locate embedded XML plist in {profile_path}")
    xml_bytes = raw[start : end + len(b"</plist>")]
    return plistlib.loads(xml_bytes)


def build_entitlements_from_profile(
    profile_path: Path,
    bundle_id: str,
    out_path: Path,
    override_entitlements: Path | None = None,
) -> Path:
    profile = parse_mobileprovision(profile_path)
    ents: dict[str, Any] = dict(profile.get("Entitlements", {}))

    if override_entitlements and override_entitlements.exists():
        extra = plistlib.loads(override_entitlements.read_bytes())
        ents.update(extra)

    team_ids = profile.get("ApplicationIdentifierPrefix") or profile.get("TeamIdentifier") or []
    team_prefix = team_ids[0] if team_ids else ""
    app_id = ents.get("application-identifier", "")
    if isinstance(app_id, str) and app_id.endswith(".*"):
        prefix = app_id[:-2]
        ents["application-identifier"] = f"{prefix}.{bundle_id}"
    elif not app_id and team_prefix:
        ents["application-identifier"] = f"{team_prefix}.{bundle_id}"

    kag = ents.get("keychain-access-groups")
    if isinstance(kag, list):
        fixed_kag = []
        for item in kag:
            if isinstance(item, str) and item.endswith(".*"):
                fixed_kag.append(f"{item[:-2]}.{bundle_id}")
            else:
                fixed_kag.append(item)
        ents["keychain-access-groups"] = fixed_kag

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as f:
        plistlib.dump(ents, f, fmt=plistlib.FMT_XML, sort_keys=True)
    return out_path


def resolve_xcframework_slice(
    xcfw_path: Path,
    target_platform: str = "iphoneos",
    required_arch: str | None = None,
) -> tuple[Path, Path | None]:
    """
    Resolve the best matching library slice inside an .xcframework for
    iphoneos / iphonesimulator / macosx.
    Returns (library_or_framework_path, optional_headers_dir).
    """
    info_path = xcfw_path / "Info.plist"
    if not info_path.exists():
        raise FileNotFoundError(f"Missing Info.plist in {xcfw_path}")
    info = plistlib.loads(info_path.read_bytes())
    pkey = normalize_platform_key(target_platform)
    want_plat = "macos" if pkey == "macosx" else "ios"
    want_sim = pkey == "iphonesimulator"
    want_arch = required_arch or ("arm64" if pkey != "macosx" else "arm64")

    for lib in info.get("AvailableLibraries", []):
        plat = str(lib.get("SupportedPlatform", "")).lower()
        variant = str(lib.get("SupportedPlatformVariant") or "").lower()
        archs = [str(a) for a in lib.get("SupportedArchitectures", [])]
        if plat != want_plat:
            continue
        if want_plat == "ios":
            if want_sim and variant != "simulator":
                continue
            if not want_sim and variant:
                continue
        if want_arch and archs and want_arch not in archs:
            continue
        ident = lib["LibraryIdentifier"]
        lib_path = lib["LibraryPath"]
        candidate = xcfw_path / ident / lib_path
        if candidate.exists():
            hdrs_rel = lib.get("HeadersPath")
            hdrs_dir = (xcfw_path / ident / hdrs_rel) if hdrs_rel else None
            if hdrs_dir and not hdrs_dir.exists():
                hdrs_dir = None
            return candidate, hdrs_dir
    raise ValueError(f"No matching slice for {pkey} (arch={want_arch}) found in {xcfw_path}")


def resolve_xcframework_ios_slice(xcfw_path: Path, target_platform: str = "iphoneos") -> Path:
    """Backward-compatible wrapper for callers expecting a single Path."""
    slc, _ = resolve_xcframework_slice(xcfw_path, target_platform)
    return slc


def _substitute_plist_vars(obj: Any, variables: dict[str, str]) -> Any:
    if isinstance(obj, str):
        def repl(m: re.Match[str]) -> str:
            expr = m.group(1) or m.group(2)
            base = expr.split(":")[0]
            val = variables.get(base)
            if val is None:
                return m.group(0)
            if ":rfc1034identifier" in expr:
                val = re.sub(r"[^A-Za-z0-9.-]", "-", val)
            return val
        return re.sub(r"\$\(([^)]+)\)|\$\{([^}]+)\}", repl, obj)
    if isinstance(obj, list):
        return [_substitute_plist_vars(x, variables) for x in obj]
    if isinstance(obj, dict):
        return {k: _substitute_plist_vars(v, variables) for k, v in obj.items()}
    return obj


def _resolve_dt_metadata(profile: XcodeProfile, target_platform: str, sdk_dir: Path | None) -> dict[str, str]:
    dt = profile.plist_dt_metadata(target_platform)
    if sdk_dir and (sdk_dir / "SDKSettings.json").exists():
        try:
            meta = json.loads((sdk_dir / "SDKSettings.json").read_text(encoding="utf-8"))
            if meta.get("Version"):
                dt["DTPlatformVersion"] = str(meta["Version"])
            if meta.get("CanonicalName"):
                dt["DTSDKName"] = str(meta["CanonicalName"])
        except Exception:
            pass
    return dt


def generate_info_plist(
    out_path: Path,
    app_name: str,
    executable_name: str,
    bundle_id: str,
    version: str,
    build_number: str,
    min_os: str,
    profile: XcodeProfile,
    sdk_dir: Path | None = None,
    base_plist: Path | None = None,
    has_storyboard: bool = False,
    target_platform: str = "iphoneos",
    icon_name: str | None = None,
    extra_plist_vars: dict[str, str] | None = None,
    ue_scene_delegate: bool = False,
) -> None:
    pkey = normalize_platform_key(target_platform)
    is_macos = pkey == "macosx"
    is_sim = pkey == "iphonesimulator"

    plist_vars = {
        "EXECUTABLE_NAME": executable_name,
        "PRODUCT_NAME": app_name,
        "PRODUCT_BUNDLE_IDENTIFIER": bundle_id,
        "PRODUCT_BUNDLE_PACKAGE_TYPE": "APPL",
        "DEVELOPMENT_LANGUAGE": "en",
        "MARKETING_VERSION": version,
        "CURRENT_PROJECT_VERSION": build_number,
        "MACOSX_DEPLOYMENT_TARGET": min_os,
        "IPHONEOS_DEPLOYMENT_TARGET": min_os,
    }
    if extra_plist_vars:
        plist_vars.update(extra_plist_vars)

    data: dict[str, Any] = {}
    if base_plist and base_plist.exists():
        data = plistlib.loads(base_plist.read_bytes())
        data = _substitute_plist_vars(data, plist_vars)

    dt_meta = _resolve_dt_metadata(profile, pkey, sdk_dir)

    if is_macos:
        supported_platform = "MacOSX"
        defaults: dict[str, Any] = {
            "CFBundleDevelopmentRegion": "en",
            "CFBundleDisplayName": app_name,
            "CFBundleExecutable": executable_name,
            "CFBundleIdentifier": bundle_id,
            "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleName": app_name,
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": version,
            "CFBundleVersion": build_number,
            "CFBundleSupportedPlatforms": [supported_platform],
            "LSMinimumSystemVersion": min_os,
            "NSHighResolutionCapable": True,
            "NSPrincipalClass": "NSApplication",
            "NSSupportsAutomaticGraphicsSwitching": True,
        }
        if icon_name:
            defaults["CFBundleIconFile"] = icon_name
    else:
        supported_platform = "iPhoneSimulator" if is_sim else "iPhoneOS"
        defaults = {
            "CFBundleDevelopmentRegion": "en",
            "CFBundleDisplayName": app_name,
            "CFBundleExecutable": executable_name,
            "CFBundleIdentifier": bundle_id,
            "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleName": app_name,
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": version,
            "CFBundleVersion": build_number,
            "CFBundleSupportedPlatforms": [supported_platform],
            "LSRequiresIPhoneOS": True,
            "MinimumOSVersion": min_os,
            "UIDeviceFamily": [1, 2],
            "UIRequiredDeviceCapabilities": ["arm64", "metal"],
            "UISupportedInterfaceOrientations": [
                "UIInterfaceOrientationPortrait",
                "UIInterfaceOrientationLandscapeLeft",
                "UIInterfaceOrientationLandscapeRight",
            ],
        }
        if ue_scene_delegate:
            # UEDeployIOS.cs: UIKit calls IOSSceneDelegate.StartEngine on scene connection.
            manifest = data.setdefault("UIApplicationSceneManifest", {})
            manifest.setdefault("UIApplicationSupportsMultipleScenes", False)
            roles = manifest.setdefault("UISceneConfigurations", {})
            role = "UIWindowSceneSessionRoleApplication"
            if not roles.get(role):
                roles[role] = [{}]
            for scene in roles[role]:
                scene.setdefault("UISceneConfigurationName", "Default Configuration")
                scene.setdefault("UISceneDelegateClassName", "IOSSceneDelegate")
        if has_storyboard:
            defaults["UILaunchStoryboardName"] = "LaunchScreen"

    defaults.update(dt_meta)
    for k, v in defaults.items():
        if v != "":
            data.setdefault(k, v)

    # Always synchronize critical identity/SDK keys
    data["CFBundleExecutable"] = executable_name
    data["CFBundleIdentifier"] = bundle_id
    data["CFBundleSupportedPlatforms"] = [supported_platform]
    if is_macos:
        data["LSMinimumSystemVersion"] = min_os
        if icon_name:
            data["CFBundleIconFile"] = icon_name
    else:
        data["MinimumOSVersion"] = min_os
    for k, v in dt_meta.items():
        if v:
            data[k] = v

    out_path.parent.mkdir(parents=True, exist_ok=True)
    # macOS apps traditionally accept XML or Binary plist; XML is easy to inspect & plutil-clean,
    # iOS apps prefer FMT_BINARY.
    fmt = plistlib.FMT_XML if is_macos else plistlib.FMT_BINARY
    with open(out_path, "wb") as f:
        plistlib.dump(data, f, fmt=fmt, sort_keys=True)


def run_rcodesign(
    rcodesign: Path,
    target: Path,
    p12_file: Path | None,
    p12_password_file: Path | None,
    p12_password: str | None,
    extra_certs: list[Path],
    entitlements_xml: Path | None,
    adhoc: bool,
    binary_identifier: str | None = None,
    hardened_runtime: bool = False,
    for_notarization: bool = False,
    timestamp_url: str | None = None,
) -> None:
    cmd = [str(rcodesign.resolve()), "sign"]
    if binary_identifier and target.is_file():
        cmd.extend(["--binary-identifier", binary_identifier])
    elif target.is_file():
        cmd.extend(["--binary-identifier", target.stem])
    if not adhoc:
        if not p12_file:
            raise ValueError("Either --p12-file or --adhoc must be provided")
        cmd.extend(["--p12-file", str(p12_file.resolve())])
        if p12_password_file:
            cmd.extend(["--p12-password-file", str(p12_password_file.resolve())])
        elif p12_password is not None:
            cmd.extend(["--p12-password", p12_password])
        for cert in extra_certs:
            cmd.extend(["--pem-file", str(cert.resolve())])
    if hardened_runtime and not target.name.endswith(".dmg"):
        cmd.extend(["--code-signature-flags", "runtime"])
    if for_notarization and not adhoc:
        cmd.append("--for-notarization")
    if timestamp_url and not adhoc:
        cmd.extend(["--timestamp-url", timestamp_url])
    run_cwd: Path | None = None
    if entitlements_xml and entitlements_xml.exists() and not target.name.endswith(".dmg"):
        # IMPORTANT (Windows rcodesign quirk): rcodesign parses `<scope>:<value>` on the first ':'.
        # A Windows absolute path like `D:\foo.entitlements` gets misparsed as scope `D`!
        # Running with cwd=entitlements_xml.parent and passing just the filename guarantees no ':'.
        run_cwd = entitlements_xml.resolve().parent
        cmd.extend(["--entitlements-xml-file", entitlements_xml.name])
    cmd.append(str(target.resolve()))
    # Do not return a command line containing a P12 password in console or JSON logs.
    print(f"[sign] {target}")
    try:
        subprocess.run(cmd, cwd=run_cwd, check=True)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"rcodesign exited with code {exc.returncode} signing {target}") from None


def sign_app_bundle_nested(
    rcodesign: Path,
    app_dir: Path,
    is_macos: bool,
    p12_file: Path | None,
    p12_password_file: Path | None,
    p12_password: str | None,
    extra_certs: list[Path],
    entitlements_xml: Path | None,
    adhoc: bool,
    hardened_runtime: bool = False,
    for_notarization: bool = False,
    timestamp_url: str | None = None,
) -> None:
    base_dir = (app_dir / "Contents") if is_macos else app_dir

    # 1) Inside-out: root dylibs (iOS Unity) & Frameworks/*.dylib, Frameworks/*.framework
    if not is_macos:
        for dylib in sorted(app_dir.glob("*.dylib")):
            run_rcodesign(
                rcodesign, dylib, p12_file, p12_password_file, p12_password,
                extra_certs, None, adhoc,
                hardened_runtime=hardened_runtime, for_notarization=for_notarization, timestamp_url=timestamp_url,
            )

    fw_dir = base_dir / "Frameworks"
    if fw_dir.exists():
        for dylib in sorted(fw_dir.glob("*.dylib")):
            run_rcodesign(
                rcodesign, dylib, p12_file, p12_password_file, p12_password,
                extra_certs, None, adhoc,
                hardened_runtime=hardened_runtime, for_notarization=for_notarization, timestamp_url=timestamp_url,
            )
        for fw in sorted(fw_dir.glob("*.framework")):
            run_rcodesign(
                rcodesign, fw, p12_file, p12_password_file, p12_password,
                extra_certs, None, adhoc,
                hardened_runtime=hardened_runtime, for_notarization=for_notarization, timestamp_url=timestamp_url,
            )

    # 2) PlugIns / AppExtensions
    plugins_dir = base_dir / "PlugIns"
    if plugins_dir.exists():
        for appex in sorted(plugins_dir.glob("*.appex")):
            run_rcodesign(
                rcodesign, appex, p12_file, p12_password_file, p12_password,
                extra_certs, None, adhoc,
                hardened_runtime=hardened_runtime, for_notarization=for_notarization, timestamp_url=timestamp_url,
            )

    # 3) Main .app bundle with entitlements
    run_rcodesign(
        rcodesign,
        app_dir,
        p12_file,
        p12_password_file,
        p12_password,
        extra_certs,
        entitlements_xml,
        adhoc,
        hardened_runtime=hardened_runtime,
        for_notarization=for_notarization,
        timestamp_url=timestamp_url,
    )


def notarize_and_staple(rcodesign: Path, artifact: Path, api_key_path: Path) -> None:
    if not api_key_path.exists():
        raise FileNotFoundError(f"App Store Connect API key JSON not found: {api_key_path}")
    cmd = [
        str(rcodesign),
        "notary-submit",
        "--api-key-path",
        str(api_key_path),
        "--wait",
        "--staple",
        str(artifact),
    ]
    print(f"[notary] {' '.join(cmd)}")
    subprocess.run(cmd, check=True)


def create_ipa_streaming(payload_root: Path, ipa_path: Path, main_executable_name: str) -> None:
    """
    Create a compliant .ipa via streaming writes (low memory even for multi-GB .pak files),
    writing Unix permissions in external_attr and using '/' separators.
    """
    ipa_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(ipa_path, "w", allowZip64=True) as zf:
        for dirpath, dirnames, filenames in os.walk(payload_root):
            dirnames.sort()
            filenames.sort()
            dp = Path(dirpath)
            rel_dir = dp.relative_to(payload_root.parent).as_posix().rstrip("/") + "/"
            di = zipfile.ZipInfo(rel_dir)
            di.create_system = 3  # Unix
            di.external_attr = (0o040755 << 16) | 0x10
            zf.writestr(di, b"")

            for fname in filenames:
                fpath = dp / fname
                rel_file = fpath.relative_to(payload_root.parent).as_posix()
                zi = zipfile.ZipInfo.from_file(fpath, arcname=rel_file)
                zi.create_system = 3  # Unix
                is_exec = (
                    fname == main_executable_name
                    or fname.endswith(".dylib")
                    or is_macho_file(fpath)
                )
                zi.external_attr = (0o100755 if is_exec else 0o100644) << 16
                compress = (
                    zipfile.ZIP_STORED
                    if fpath.suffix.lower() in STORED_EXTENSIONS
                    else zipfile.ZIP_DEFLATED
                )
                zi.compress_type = compress
                with open(fpath, "rb") as src, zf.open(zi, "w", force_zip64=(fpath.stat().st_size > 2**31)) as dst:
                    shutil.copyfileobj(src, dst, length=4 * 1024 * 1024)


def _copy_item(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True, symlinks=True)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def main() -> int:
    parser = argparse.ArgumentParser(description="XCodeCross Universal Apple Packager (.app / .ipa / .dmg + Sign + Notary)")
    parser.add_argument("--binary", required=True, type=Path, help="Compiled thin or Universal Mach-O executable")
    parser.add_argument("--app-name", required=True, help="Bundle display & .app directory name")
    parser.add_argument("--bundle-id", required=True, help="CFBundleIdentifier (e.g. com.xcross.hello)")
    parser.add_argument("--out-dir", required=True, type=Path, help="Output directory for .app & .ipa/.dmg")
    parser.add_argument("--ipa-out", type=Path, default=None, help="Output .ipa file path (iOS)")
    parser.add_argument("--dmg-out", type=Path, default=None, help="Output .dmg file path (macOS)")
    parser.add_argument("--dmg", action="store_true", help="Create <out-dir>/<app-name>.dmg (macOS)")
    parser.add_argument("--dmg-volname", default=None, help="Mounted DMG volume name (default: --app-name)")
    parser.add_argument("--no-applications-link", action="store_true", help="Omit /Applications symlink inside DMG")
    parser.add_argument("--version", default="1.0.0")
    parser.add_argument("--build-number", default="1")
    parser.add_argument("--min-ios", default=None, help="Minimum iOS version (default: 15.0)")
    parser.add_argument("--min-macos", default=None, help="Minimum macOS version (default: 13.0)")
    parser.add_argument(
        "--platform",
        choices=["auto", "iphoneos", "iphonesimulator", "macosx", "macos"],
        default="auto",
        help="Target platform (default: auto-detect from Mach-O LC_BUILD_VERSION)",
    )
    parser.add_argument("--profile", default=None, help="Xcode profile name/path (default: active profile)")
    parser.add_argument("--sdk-dir", type=Path, default=None)
    parser.add_argument("--base-plist", type=Path, default=None)
    parser.add_argument("--icon", type=Path, default=None, help="macOS app icon (.icns or .png; auto-synthesizes if omitted)")
    parser.add_argument("--no-default-icon", action="store_true", help="Do not auto-generate default AppIcon.icns on macOS")
    parser.add_argument("--template-dir", type=Path, default=None, help="Dir containing LaunchScreen.storyboardc / Assets.car")
    parser.add_argument("--resource", action="append", default=[], type=Path, help="Extra file/dir copied into bundle resources (repeatable)")
    parser.add_argument("--xcframework", action="append", default=[], type=Path, help=".xcframework to slice & embed into Frameworks/")
    parser.add_argument("--framework", action="append", default=[], type=Path, help=".framework or .dylib to embed into Frameworks/")
    parser.add_argument("--mobileprovision", type=Path, default=None)
    parser.add_argument("--entitlements", type=Path, default=None)
    parser.add_argument("--p12-file", type=Path, default=None)
    parser.add_argument("--p12-password-file", type=Path, default=None)
    parser.add_argument("--p12-password", default=None)
    parser.add_argument("--wwdr-cert", action="append", default=[], type=Path, help="Apple WWDR intermediate cert (.pem/.cer)")
    parser.add_argument("--adhoc", action="store_true", help="Ad-hoc sign (for Mac/Simulator/Diff verification without Apple Dev cert)")
    parser.add_argument("--hardened-runtime", action="store_true", help="Enable macOS Hardened Runtime (--code-signature-flags runtime)")
    parser.add_argument("--for-notarization", action="store_true", help="Enable rcodesign --for-notarization checks (requires Developer ID cert)")
    parser.add_argument("--timestamp-url", default=None, help="RFC3161 timestamp server URL (e.g. http://timestamp.apple.com/ts01)")
    parser.add_argument("--notarize", action="store_true", help="Submit packaged macOS .dmg/.app to Apple Notary API & staple ticket")
    parser.add_argument("--api-key-path", type=Path, default=None, help="App Store Connect API key JSON for --notarize")
    parser.add_argument("--no-sign", action="store_true", help="Skip code signing")
    parser.add_argument("--rcodesign", type=Path, default=None)
    args = parser.parse_args()

    if not args.binary.exists():
        print(f"[FAIL] Binary not found: {args.binary}", file=sys.stderr)
        return 1
    if not is_macho_file(args.binary):
        print(f"[FAIL] Not a valid Mach-O binary: {args.binary}", file=sys.stderr)
        return 1

    profile = load_profile(args.profile)
    raw_plat = detect_macho_platform(args.binary) if args.platform == "auto" else args.platform
    target_platform = normalize_platform_key(raw_plat)
    is_macos = target_platform == "macosx"
    min_os = (args.min_macos or "13.0") if is_macos else (args.min_ios or "15.0")

    print(f"[pack] Profile={profile.name} (Xcode {profile.xcode_version or 'unknown'}) Platform={target_platform} MinOS={min_os}")

    exe_name = args.app_name
    args.out_dir.mkdir(parents=True, exist_ok=True)

    if is_macos:
        app_dir = args.out_dir / f"{args.app_name}.app"
        if app_dir.exists():
            shutil.rmtree(app_dir)
        contents_dir = app_dir / "Contents"
        macos_dir = contents_dir / "MacOS"
        res_dir = contents_dir / "Resources"
        fw_out = contents_dir / "Frameworks"
        macos_dir.mkdir(parents=True, exist_ok=True)
        res_dir.mkdir(parents=True, exist_ok=True)

        shutil.copy2(args.binary, macos_dir / exe_name)
        (contents_dir / "PkgInfo").write_bytes(b"APPL????")

        # Handle app icon (.icns)
        icon_stem: str | None = None
        if args.icon and args.icon.exists():
            if args.icon.suffix.lower() == ".icns":
                shutil.copy2(args.icon, res_dir / args.icon.name)
                icon_stem = args.icon.stem
            else:
                generate_icns(res_dir / "AppIcon.icns", source_png=args.icon, label=args.app_name[:2].upper())
                icon_stem = "AppIcon"
        elif not args.no_default_icon:
            generate_icns(res_dir / "AppIcon.icns", source_png=None, label=args.app_name[:2].upper())
            icon_stem = "AppIcon"

        for res in args.resource:
            if not res.exists():
                print(f"[WARN] Resource not found, skipping: {res}")
                continue
            _copy_item(res, res_dir / res.name)

        if args.xcframework or args.framework:
            fw_out.mkdir(parents=True, exist_ok=True)
            for xcfw in args.xcframework:
                slc, _ = resolve_xcframework_slice(xcfw, target_platform)
                if slc.suffix.lower() == ".a":
                    print(f"[xcfw] Static archive {slc.name} is link-time only; not embedded into Frameworks/")
                    continue
                _copy_item(slc, fw_out / slc.name)
                print(f"[xcfw] Embedded {target_platform} slice: {slc} -> {fw_out / slc.name}")
            for fw in args.framework:
                _copy_item(fw, fw_out / fw.name)

        generate_info_plist(
            out_path=contents_dir / "Info.plist",
            app_name=args.app_name,
            executable_name=exe_name,
            bundle_id=args.bundle_id,
            version=args.version,
            build_number=args.build_number,
            min_os=min_os,
            profile=profile,
            sdk_dir=args.sdk_dir,
            base_plist=args.base_plist,
            has_storyboard=False,
            target_platform=target_platform,
            icon_name=icon_stem,
        )

        resolved_entitlements = args.entitlements
        if args.mobileprovision and args.mobileprovision.exists():
            shutil.copy2(args.mobileprovision, contents_dir / "embedded.provisionprofile")
            resolved_entitlements = build_entitlements_from_profile(
                profile_path=args.mobileprovision,
                bundle_id=args.bundle_id,
                out_path=args.out_dir / f"{args.app_name}.entitlements.plist",
                override_entitlements=args.entitlements,
            )

        is_adhoc = args.adhoc or (args.p12_file is None)
        rcodesign: Path | None = None
        if not args.no_sign:
            rcodesign = find_rcodesign(args.rcodesign)
            sign_app_bundle_nested(
                rcodesign=rcodesign,
                app_dir=app_dir,
                is_macos=True,
                p12_file=args.p12_file,
                p12_password_file=args.p12_password_file,
                p12_password=args.p12_password,
                extra_certs=args.wwdr_cert,
                entitlements_xml=resolved_entitlements,
                adhoc=is_adhoc,
                hardened_runtime=args.hardened_runtime,
                for_notarization=args.for_notarization,
                timestamp_url=args.timestamp_url,
            )

        print(f"[OK] Packaged macOS .app: {app_dir}")

        dmg_out = args.dmg_out or ((args.out_dir / f"{args.app_name}.dmg") if args.dmg else None)
        if dmg_out:
            dmg_stage = args.out_dir / f"._dmg_stage_{args.app_name}"
            if dmg_stage.exists():
                shutil.rmtree(dmg_stage)
            dmg_stage.mkdir(parents=True, exist_ok=True)
            shutil.copytree(app_dir, dmg_stage / app_dir.name, symlinks=True)
            volname = args.dmg_volname or args.app_name
            dmg_info = create_udzo_dmg_from_dir(
                src_dir=dmg_stage,
                dmg_out=dmg_out,
                vol_name=volname,
                applications_link=not args.no_applications_link,
            )
            shutil.rmtree(dmg_stage, ignore_errors=True)
            if not args.no_sign and rcodesign:
                run_rcodesign(
                    rcodesign=rcodesign,
                    target=dmg_out,
                    p12_file=args.p12_file,
                    p12_password_file=args.p12_password_file,
                    p12_password=args.p12_password,
                    extra_certs=args.wwdr_cert,
                    entitlements_xml=None,
                    adhoc=is_adhoc,
                    binary_identifier=args.bundle_id,
                    for_notarization=args.for_notarization,
                    timestamp_url=args.timestamp_url,
                )
            print(f"[OK] Packaged macOS .dmg: {dmg_out} ({dmg_out.stat().st_size:,} bytes, vol={volname}, raw={dmg_info['hfs_uncompressed_bytes']:,}B)")

        if args.notarize:
            if not rcodesign:
                rcodesign = find_rcodesign(args.rcodesign)
            api_key = args.api_key_path or (Path(os.environ["XCROSS_NOTARY_API_KEY"]) if os.environ.get("XCROSS_NOTARY_API_KEY") else None)
            if not api_key:
                print("[FAIL] --notarize requires --api-key-path or XCROSS_NOTARY_API_KEY", file=sys.stderr)
                return 1
            notarize_and_staple(rcodesign, dmg_out or app_dir, api_key)
        return 0

    # Validate before replacing an existing app or starting a signing operation.
    binary = ios_executable(args.binary)
    ue_scene_delegate = uses_ue_scene_delegate(binary)
    payload_dir = args.out_dir / "Payload"
    app_dir = payload_dir / f"{args.app_name}.app"
    if app_dir.exists():
        shutil.rmtree(app_dir)
    app_dir.mkdir(parents=True, exist_ok=True)

    shutil.copy2(binary, app_dir / exe_name)

    has_storyboard = False
    if args.template_dir and args.template_dir.exists():
        for item in args.template_dir.iterdir():
            _copy_item(item, app_dir / item.name)
            if item.name.startswith("LaunchScreen.storyboard"):
                has_storyboard = True

    for res in args.resource:
        if not res.exists():
            print(f"[WARN] Resource not found, skipping: {res}")
            continue
        _copy_item(res, app_dir / res.name)

    if args.xcframework or args.framework:
        fw_out = app_dir / "Frameworks"
        fw_out.mkdir(parents=True, exist_ok=True)
        for xcfw in args.xcframework:
            slc, _ = resolve_xcframework_slice(xcfw, target_platform)
            if slc.suffix.lower() == ".a":
                print(f"[xcfw] Static archive {slc.name} is link-time only; not embedded into Frameworks/")
                continue
            _copy_item(slc, fw_out / slc.name)
            print(f"[xcfw] Embedded {target_platform} slice: {slc} -> {fw_out / slc.name}")
        for fw in args.framework:
            _copy_item(fw, fw_out / fw.name)

    generate_info_plist(
        out_path=app_dir / "Info.plist",
        app_name=args.app_name,
        executable_name=exe_name,
        bundle_id=args.bundle_id,
        version=args.version,
        build_number=args.build_number,
        min_os=min_os,
        profile=profile,
        sdk_dir=args.sdk_dir,
        base_plist=args.base_plist,
        has_storyboard=has_storyboard,
        ue_scene_delegate=ue_scene_delegate,
        target_platform=target_platform,
    )

    resolved_entitlements = args.entitlements
    if args.mobileprovision and args.mobileprovision.exists():
        shutil.copy2(args.mobileprovision, app_dir / "embedded.mobileprovision")
        resolved_entitlements = build_entitlements_from_profile(
            profile_path=args.mobileprovision,
            bundle_id=args.bundle_id,
            out_path=args.out_dir / f"{args.app_name}.entitlements.plist",
            override_entitlements=args.entitlements,
        )
        print(f"[entitlements] Generated: {resolved_entitlements}")

    if not args.no_sign:
        rcodesign = find_rcodesign(args.rcodesign)
        sign_app_bundle_nested(
            rcodesign=rcodesign,
            app_dir=app_dir,
            is_macos=False,
            p12_file=args.p12_file,
            p12_password_file=args.p12_password_file,
            p12_password=args.p12_password,
            extra_certs=args.wwdr_cert,
            entitlements_xml=resolved_entitlements,
            adhoc=args.adhoc or (args.p12_file is None),
        )

    ipa_out = args.ipa_out or (args.out_dir / f"{args.app_name}.ipa")
    create_ipa_streaming(payload_dir, ipa_out, exe_name)
    print(f"[OK] Packaged .app: {app_dir}")
    print(f"[OK] Packaged .ipa: {ipa_out} ({ipa_out.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
