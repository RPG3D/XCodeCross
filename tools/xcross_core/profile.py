#!/usr/bin/env python3
"""
XCodeCross Versioned Xcode Profile Loader (Data-Only Xcode Version Decoupling)

Resolves the active Xcode profile from:
  1. Explicit --profile <name-or-path>
  2. Environment variable XCROSS_PROFILE
  3. <XCROSS_ROOT>/profiles/active.json  ({"active": "xcode-26.6"})
  4. Latest profiles/xcode-*/profile.json
  5. Legacy fallback to <XCROSS_ROOT>/sdks/ (zero breaking changes)
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def detect_xcross_root(start: Path | None = None) -> Path:
    env_root = os.environ.get("XCROSS_ROOT")
    if env_root and Path(env_root).exists():
        return Path(env_root).resolve()
    cur = (start or Path(__file__).resolve()).resolve()
    for p in [cur, *cur.parents]:
        if (p / "toolchain" / "llvm" / "bin").exists() or (p / "profiles").exists() or (p / "sdks").exists():
            return p
    return Path.cwd().resolve()


@dataclass
class SdkMeta:
    platform: str  # "iphoneos" | "iphonesimulator" | "macosx"
    path: Path
    canonical_name: str
    version: str
    build_version: str = ""
    platform_build: str = ""
    default_deployment_target: str = ""
    min_deployment_target: str = ""
    archs: list[str] = field(default_factory=list)
    rt_lib: str = ""

    def exists(self) -> bool:
        return self.path.exists()


@dataclass
class XcodeProfile:
    name: str
    profile_dir: Path
    xcross_root: Path
    xcode_version: str
    xcode_build: str
    dt_xcode: str
    dt_xcode_build: str
    darwin_rt_dir: Path
    sdks: dict[str, SdkMeta] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)
    source: Path | None = None

    def sdk_for(self, platform: str) -> SdkMeta:
        key = normalize_platform_key(platform)
        if key in self.sdks:
            return self.sdks[key]
        # Construct fallback SDK path
        dir_map = {
            "iphoneos": "iPhoneOS.sdk",
            "iphonesimulator": "iPhoneSimulator.sdk",
            "macosx": "MacOSX.sdk",
        }
        rt_map = {
            "iphoneos": "libclang_rt.ios.a",
            "iphonesimulator": "libclang_rt.iossim.a",
            "macosx": "libclang_rt.osx.a",
        }
        cand = self.profile_dir / dir_map[key]
        if not cand.exists():
            cand = self.xcross_root / "sdks" / dir_map[key]
        return _read_sdk_meta_from_dir(key, cand, rt_map[key])

    def rt_lib_path(self, platform: str) -> Path:
        meta = self.sdk_for(platform)
        return self.darwin_rt_dir / meta.rt_lib

    def plist_dt_metadata(self, platform: str) -> dict[str, str]:
        sdk = self.sdk_for(platform)
        key = normalize_platform_key(platform)
        platform_name = key
        out: dict[str, str] = {
            "DTPlatformName": platform_name,
            "DTPlatformVersion": sdk.version,
            "DTSDKName": sdk.canonical_name or f"{platform_name}{sdk.version}",
            "DTXcode": self.dt_xcode,
            "DTXcodeBuild": self.dt_xcode_build or self.xcode_build,
            "DTCompiler": "com.apple.compilers.llvm.clang.1_0",
        }
        if sdk.build_version:
            out["DTSDKBuild"] = sdk.build_version
        if sdk.platform_build:
            out["DTPlatformBuild"] = sdk.platform_build
        elif sdk.build_version:
            out["DTPlatformBuild"] = sdk.build_version
        return out


def normalize_platform_key(platform: str) -> str:
    p = (platform or "iphoneos").strip().lower()
    if p in ("ios", "iphoneos"):
        return "iphoneos"
    if p in ("iossim", "ios-sim", "ios-simulator", "iphonesimulator", "simulator"):
        return "iphonesimulator"
    if p in ("macos", "macosx", "osx", "darwin"):
        return "macosx"
    raise ValueError(f"Unsupported Apple platform: {platform}")


def _read_sdk_meta_from_dir(platform_key: str, sdk_dir: Path, rt_lib: str) -> SdkMeta:
    version = ""
    canonical = ""
    default_dep = ""
    min_dep = ""
    archs: list[str] = []
    settings = sdk_dir / "SDKSettings.json"
    if settings.exists():
        try:
            data = json.loads(settings.read_text(encoding="utf-8"))
            version = str(data.get("Version", ""))
            canonical = str(data.get("CanonicalName", ""))
            default_dep = str(data.get("DefaultDeploymentTarget", ""))
            st = (data.get("SupportedTargets") or {}).get(platform_key, {})
            if not st and platform_key == "macosx":
                st = (data.get("SupportedTargets") or {}).get("macosx", {})
            min_dep = str(st.get("MinimumDeploymentTarget", ""))
            archs = list(st.get("Archs", []))
        except Exception:
            pass
    if not canonical and version:
        canonical = f"{platform_key}{version}"
    return SdkMeta(
        platform=platform_key,
        path=sdk_dir,
        canonical_name=canonical,
        version=version,
        default_deployment_target=default_dep,
        min_deployment_target=min_dep,
        archs=archs,
        rt_lib=rt_lib,
    )


def _resolve_path_rel(base: Path, val: str) -> Path:
    p = Path(val)
    if p.is_absolute():
        return p
    return (base / p).resolve()


def load_profile(
    profile_ref: str | Path | None = None,
    xcross_root: Path | None = None,
) -> XcodeProfile:
    root = (xcross_root or detect_xcross_root()).resolve()
    profiles_dir = root / "profiles"

    selected_json: Path | None = None
    ref = str(profile_ref) if profile_ref is not None else os.environ.get("XCROSS_PROFILE", "").strip()

    if ref:
        cand_path = Path(ref)
        if cand_path.is_file():
            selected_json = cand_path.resolve()
        elif cand_path.is_dir() and (cand_path / "profile.json").exists():
            selected_json = (cand_path / "profile.json").resolve()
        elif (profiles_dir / ref / "profile.json").exists():
            selected_json = (profiles_dir / ref / "profile.json").resolve()
        elif ref != "legacy-sdks":
            raise FileNotFoundError(f"Xcode profile not found: {ref} (searched {profiles_dir})")

    # Build plans pass this synthesized name back to the packager. Keep the
    # original SDK selection even when another profile has since become active.
    if selected_json is None and not ref:
        active_file = profiles_dir / "active.json"
        if active_file.exists():
            try:
                active_name = json.loads(active_file.read_text(encoding="utf-8")).get("active", "").strip()
                if active_name and (profiles_dir / active_name / "profile.json").exists():
                    selected_json = (profiles_dir / active_name / "profile.json").resolve()
            except Exception:
                pass

    if selected_json is None and not ref and profiles_dir.exists():
        found = sorted(profiles_dir.glob("*/profile.json"), reverse=True)
        if found:
            selected_json = found[0].resolve()

    if selected_json is not None:
        pdir = selected_json.parent
        data = json.loads(selected_json.read_text(encoding="utf-8"))
        rt_raw = data.get("darwin_rt_dir", "darwin-rt")
        rt_dir = _resolve_path_rel(pdir, rt_raw)
        if not rt_dir.exists() and (root / "sdks" / "darwin-rt").exists():
            rt_dir = (root / "sdks" / "darwin-rt").resolve()

        sdks: dict[str, SdkMeta] = {}
        rt_defaults = {
            "iphoneos": "libclang_rt.ios.a",
            "iphonesimulator": "libclang_rt.iossim.a",
            "macosx": "libclang_rt.osx.a",
        }
        for key, entry in (data.get("sdks") or {}).items():
            nkey = normalize_platform_key(key)
            sdk_path = _resolve_path_rel(pdir, entry.get("path", ""))
            disk_meta = _read_sdk_meta_from_dir(nkey, sdk_path, entry.get("rt_lib", rt_defaults[nkey]))
            sdks[nkey] = SdkMeta(
                platform=nkey,
                path=sdk_path,
                canonical_name=entry.get("canonical_name") or disk_meta.canonical_name,
                version=entry.get("version") or disk_meta.version,
                build_version=entry.get("build_version") or "",
                platform_build=entry.get("platform_build") or "",
                default_deployment_target=entry.get("default_deployment_target") or disk_meta.default_deployment_target,
                min_deployment_target=entry.get("min_deployment_target") or disk_meta.min_deployment_target,
                archs=entry.get("archs") or disk_meta.archs,
                rt_lib=entry.get("rt_lib") or rt_defaults[nkey],
            )

        return XcodeProfile(
            name=data.get("name", pdir.name),
            profile_dir=pdir,
            xcross_root=root,
            xcode_version=str(data.get("xcode_version", "")),
            xcode_build=str(data.get("xcode_build", "")),
            dt_xcode=str(data.get("dt_xcode", "")),
            dt_xcode_build=str(data.get("dt_xcode_build", "")),
            darwin_rt_dir=rt_dir,
            sdks=sdks,
            raw=data,
            source=selected_json,
        )

    # Legacy fallback: synthesize profile dynamically from <root>/sdks
    sdks_dir = root / "sdks"
    rt_dir = sdks_dir / "darwin-rt"
    sdks = {
        "iphoneos": _read_sdk_meta_from_dir("iphoneos", sdks_dir / "iPhoneOS.sdk", "libclang_rt.ios.a"),
        "iphonesimulator": _read_sdk_meta_from_dir("iphonesimulator", sdks_dir / "iPhoneSimulator.sdk", "libclang_rt.iossim.a"),
        "macosx": _read_sdk_meta_from_dir("macosx", sdks_dir / "MacOSX.sdk", "libclang_rt.osx.a"),
    }
    inferred_ver = sdks["iphoneos"].version or sdks["macosx"].version or "0.0"
    return XcodeProfile(
        name="legacy-sdks",
        profile_dir=sdks_dir,
        xcross_root=root,
        xcode_version=inferred_ver,
        xcode_build="",
        dt_xcode="",
        dt_xcode_build="",
        darwin_rt_dir=rt_dir,
        sdks=sdks,
        raw={},
    )


def list_profiles(xcross_root: Path | None = None) -> tuple[str, list[Path]]:
    root = (xcross_root or detect_xcross_root()).resolve()
    profiles_dir = root / "profiles"
    active = ""
    af = profiles_dir / "active.json"
    if af.exists():
        try:
            active = json.loads(af.read_text(encoding="utf-8")).get("active", "")
        except Exception:
            pass
    items = sorted(profiles_dir.glob("*/profile.json")) if profiles_dir.exists() else []
    return active, items


def set_active_profile(profile_name: str, xcross_root: Path | None = None) -> Path:
    root = (xcross_root or detect_xcross_root()).resolve()
    profiles_dir = root / "profiles"
    pjson = profiles_dir / profile_name / "profile.json"
    if not pjson.exists():
        raise FileNotFoundError(f"Profile does not exist: {pjson}")
    af = profiles_dir / "active.json"
    af.write_text(json.dumps({"active": profile_name}, indent=2) + "\n", encoding="utf-8")
    return af
