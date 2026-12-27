#!/usr/bin/env python3
"""
UE5 Adapter for XCodeCross (isolated from core Xcode toolchain).

Handles UE5-generated PBXLegacyTarget .xcodeproj builds by delegating compilation
to UnrealBuildTool (WindowsCrossIOSToolChain) and packaging to xcross_pack.py.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


def detect_ue5_uproject(pbxproj: Path, legacy_target: dict[str, Any]) -> Path | None:
    args_str = str(legacy_target.get("build_arguments_string", ""))
    m = re.search(r'([A-Za-z]:\\[^"\r\n]+\.uproject|/[^"\r\n]+\.uproject)', args_str)
    if m and Path(m.group(1)).exists():
        return Path(m.group(1)).resolve()
    text = pbxproj.read_text(encoding="utf-8", errors="ignore")
    m_ref = re.search(r'path\s*=\s*"?([^";\r\n]+\.uproject)"?;', text)
    if m_ref:
        cand = (pbxproj.parent.parent / m_ref.group(1)).resolve()
        if cand.exists():
            return cand
    return None


def find_ue_root(explicit: Path | None) -> Path:
    if explicit and explicit.exists():
        return explicit
    env_ue = os.environ.get("UE_ROOT") or os.environ.get("XCROSS_UE_ROOT")
    if env_ue and Path(env_ue).exists():
        return Path(env_ue)
    default_ue = Path(r"D:\UE\UnrealEngineSourceCode")
    if default_ue.exists():
        return default_ue
    raise FileNotFoundError("UE root not found. Pass --ue-root or set UE_ROOT.")


def build_and_pack_ue5_legacy_target(
    pbxproj: Path,
    legacy_target: dict[str, Any],
    uproject: Path,
    configuration: str,
    sdk: str,
    xcross_root: Path,
    profile_name: str,
    ue_root_opt: Path | None = None,
    out_dir_opt: Path | None = None,
    ipa_out_opt: Path | None = None,
    bundle_id_opt: str | None = None,
    resources: list[Path] | None = None,
    p12_file: Path | None = None,
    p12_password_file: Path | None = None,
    mobileprovision: Path | None = None,
    max_jobs: int = 12,
    skip_compile: bool = False,
) -> int:
    settings = legacy_target.get("settings") or {}
    target_name = settings.get("UE_BUILD_TARGET_NAME") or legacy_target.get("name") or pbxproj.parent.stem
    min_ios = settings.get("IPHONEOS_DEPLOYMENT_TARGET") or "15.0"

    bundle_id = bundle_id_opt or settings.get("PRODUCT_BUNDLE_IDENTIFIER") or ""
    if not bundle_id or "$(" in bundle_id:
        ini = uproject.parent / "Config" / "DefaultEngine.ini"
        if ini.exists():
            m_bid = re.search(r"^\s*BundleIdentifier\s*=\s*(\S+)", ini.read_text(encoding="utf-8", errors="ignore"), re.M)
            if m_bid:
                bundle_id = m_bid.group(1).strip()
    if not bundle_id:
        bundle_id = f"com.xcross.{target_name.lower()}"

    ue_root = find_ue_root(ue_root_opt)
    dotnet = ue_root / "Engine" / "Binaries" / "ThirdParty" / "DotNet" / "8.0.300" / "win-x64" / "dotnet.exe"
    ubt = ue_root / "Engine" / "Binaries" / "DotNET" / "UnrealBuildTool" / "UnrealBuildTool.dll"
    arch_flag = "iossimulator" if sdk == "iphonesimulator" else "arm64"

    env = os.environ.copy()
    env["XCROSS_ROOT"] = str(xcross_root)
    env["XCROSS_PROFILE"] = profile_name
    env["XCROSS_LOCAL_IOS"] = "1"

    if not skip_compile:
        cmd = [
            str(dotnet),
            str(ubt),
            target_name,
            "IOS",
            configuration,
            f"-architecture={arch_flag}",
            f"-project={uproject}",
            "-NoUBA",
            f"-MaxParallelActions={max_jobs}",
        ]
        print(f"[ue5-adapter] {' '.join(cmd)}")
        subprocess.run(cmd, env=env, check=True)

    bin_dir = uproject.parent / "Binaries" / "IOS"
    suffix = "" if configuration == "Development" else f"-IOS-{configuration}"
    candidates = [
        bin_dir / f"{target_name}{suffix}",
        bin_dir / f"{target_name}-IOS-{configuration}",
        bin_dir / target_name,
    ]
    binary = next((c for c in candidates if c.exists() and c.is_file()), None)
    if not binary:
        raise FileNotFoundError(f"Compiled UE5 binary not found in {bin_dir}: tried {[c.name for c in candidates]}")

    out_dir = out_dir_opt or (uproject.parent / "Binaries" / "IOS" / f"xcross_out_{sdk}")
    ipa_out = ipa_out_opt or (out_dir / f"{target_name}-{sdk}.ipa")
    tpl_dir = xcross_root / "templates" / "ios-minimal"
    pack_script = xcross_root / "tools" / "xcross-pack" / "xcross_pack.py"

    pack_cmd = [
        sys.executable,
        str(pack_script),
        "--binary", str(binary),
        "--app-name", target_name,
        "--bundle-id", bundle_id,
        "--out-dir", str(out_dir),
        "--ipa-out", str(ipa_out),
        "--min-ios", min_ios,
        "--platform", sdk,
        "--profile", profile_name,
    ]
    if tpl_dir.exists():
        pack_cmd.extend(["--template-dir", str(tpl_dir)])
    for res in (resources or []):
        pack_cmd.extend(["--resource", str(res)])
    if mobileprovision:
        pack_cmd.extend(["--mobileprovision", str(mobileprovision)])
    if p12_file:
        pack_cmd.extend(["--p12-file", str(p12_file)])
        if p12_password_file:
            pack_cmd.extend(["--p12-password-file", str(p12_password_file)])
    else:
        pack_cmd.append("--adhoc")

    print(f"[ue5-adapter] {' '.join(pack_cmd)}")
    subprocess.run(pack_cmd, env=env, check=True)
    return 0
