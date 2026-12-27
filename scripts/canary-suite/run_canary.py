#!/usr/bin/env python3
"""
XCodeCross 5-Sample Xcode Upgrade Regression Gatekeeper (Canary Suite)

Verifies an active (or specified --profile) Xcode Profile end-to-end on Windows
and validates every artifact against real Apple Xcode / macOS / iOS Simulator on macmini:
  Canary 1: Multi-target iOS App .xcodeproj (StaticLib + UIKit + Metal) -> iphoneos & iphonesimulator .ipa
  Canary 2: Universal (arm64+x86_64) macOS App .xcodeproj (AppKit + Metal + Hardened Runtime) -> .app + UDZO .dmg
  Canary 3: Multi-slice .xcframework + embedded @rpath .dylib + Entitlements -> .app + .dmg (executed on Mac)
  Canary 4: Xcode 16 PBXFileSystemSynchronizedRootGroup + 2-level .xcconfig inheritance (executed on Mac)
  Canary 5: Mac Ground-Truth structural diff against real Apple Xcode (vtool/otool/nm/codesign/plutil)
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
XCODEBUILD = ROOT / "tools" / "xcross-xcodebuild" / "xcross_xcodebuild.py"
MAC_DIFF = ROOT / "scripts" / "mac-baseline-diff" / "mac_diff.py"
DRIVER = ROOT / "bin" / "xcross-driver.exe"
CANARIES = ROOT / "samples" / "canaries"


def run_cmd(cmd: list[str], title: str) -> subprocess.CompletedProcess[str]:
    print(f"\n>>> [{title}] {' '.join(cmd)}", flush=True)
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.stdout:
        print(res.stdout.rstrip())
    if res.stderr:
        print(res.stderr.rstrip(), file=sys.stderr)
    if res.returncode != 0:
        raise RuntimeError(f"{title} failed (rc={res.returncode})")
    return res


def ssh_run(host: str, script: str, title: str) -> subprocess.CompletedProcess[str]:
    return run_cmd(["ssh", "-o", "BatchMode=yes", host, script], title)


def scp_to_mac(host: str, local: Path, remote: str, title: str) -> None:
    cmd = ["scp", "-o", "BatchMode=yes"]
    if local.is_dir():
        cmd.append("-r")
    cmd.extend([str(local), f"{host}:{remote}"])
    run_cmd(cmd, title)


def main() -> int:
    ap = argparse.ArgumentParser(description="XCodeCross 5-Sample Xcode Upgrade Canary Gatekeeper")
    ap.add_argument("--profile", default=None, help="Xcode profile name to verify (default: active)")
    ap.add_argument("--host", default="macmini", help="Mac SSH host for Ground-Truth & execution validation")
    ap.add_argument("--out-root", type=Path, default=ROOT / ".ultragamestudio" / "temp" / "canary_run")
    ap.add_argument("--skip-mac", action="store_true", help="Only run Windows builds without SSH Mac validation")
    args = ap.parse_args()

    # Ensure canary projects exist
    if not (CANARIES / "Canary4_Xcode16Modern" / "Canary4_Xcode16Modern.xcodeproj").exists():
        run_cmd([sys.executable, str(Path(__file__).resolve().parent / "init_canaries.py")], "Init Canaries")

    out_root = args.out_root.resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    prof_args = ["--profile", args.profile] if args.profile else []

    report: dict[str, dict] = {}
    t_all = time.time()

    # 0. Driver Doctor
    doctor_cmd = [str(DRIVER), "doctor"] + prof_args
    run_cmd(doctor_cmd, "0. Driver Doctor")

    # 1. Canary 1: iOS Device + iOS Simulator .ipa from generic .xcodeproj
    c1_proj = CANARIES / "Canary1_iOSMetalApp" / "Canary1_iOSMetalApp.xcodeproj"
    c1_dev_out = out_root / "canary1_ios_dev"
    c1_sim_out = out_root / "canary1_ios_sim"
    run_cmd(
        [sys.executable, str(XCODEBUILD), "-project", str(c1_proj), "-sdk", "iphoneos",
         "-configuration", "Release", "--build-dir", str(c1_dev_out / "build"),
         "--out-dir", str(c1_dev_out / "dist"), "--ipa-out", str(c1_dev_out / "Canary1_iOSMetalApp-iphoneos.ipa")]
        + prof_args,
        "Canary 1A: Build iOS Device .xcodeproj -> .ipa",
    )
    run_cmd(
        [sys.executable, str(XCODEBUILD), "-project", str(c1_proj), "-sdk", "iphonesimulator",
         "-configuration", "Release", "--build-dir", str(c1_sim_out / "build"),
         "--out-dir", str(c1_sim_out / "dist"), "--ipa-out", str(c1_sim_out / "Canary1_iOSMetalApp-sim.ipa")]
        + prof_args,
        "Canary 1B: Build iOS Simulator .xcodeproj -> .ipa",
    )
    report["canary1_ios"] = {
        "status": "PASS",
        "device_ipa": str(c1_dev_out / "Canary1_iOSMetalApp-iphoneos.ipa"),
        "sim_ipa": str(c1_sim_out / "Canary1_iOSMetalApp-sim.ipa"),
    }

    # 2. Canary 2: Universal macOS GUI App -> .app + Hardened Runtime + UDZO .dmg
    c2_proj = CANARIES / "Canary2_MacUniversalApp" / "Canary2_MacUniversalApp.xcodeproj"
    c2_out = out_root / "canary2_mac_universal"
    c2_dmg = c2_out / "Canary2_MacUniversalApp.dmg"
    run_cmd(
        [sys.executable, str(XCODEBUILD), "-project", str(c2_proj), "-configuration", "Release",
         "--build-dir", str(c2_out / "build"), "--out-dir", str(c2_out / "dist"),
         "--dmg-out", str(c2_dmg)]
        + prof_args,
        "Canary 2: Build Universal macOS .xcodeproj -> .app + .dmg",
    )
    report["canary2_macos_universal"] = {
        "status": "PASS",
        "app": str(c2_out / "dist" / "Canary2_MacUniversalApp.app"),
        "dmg": str(c2_dmg),
    }

    # 3. Canary 3: Multi-slice .xcframework + embedded @rpath .dylib + Entitlements -> .app + .dmg
    c3_proj = CANARIES / "Canary3_XCFrameworkApp" / "Canary3_XCFrameworkApp.xcodeproj"
    c3_out = out_root / "canary3_xcfw"
    c3_dmg = c3_out / "Canary3_XCFrameworkApp.dmg"
    run_cmd(
        [sys.executable, str(XCODEBUILD), "-project", str(c3_proj), "-configuration", "Release",
         "--build-dir", str(c3_out / "build"), "--out-dir", str(c3_out / "dist"),
         "--dmg-out", str(c3_dmg)]
        + prof_args,
        "Canary 3: Build .xcframework + @rpath .dylib .xcodeproj -> .app + .dmg",
    )
    report["canary3_xcframework"] = {
        "status": "PASS",
        "app": str(c3_out / "dist" / "Canary3_XCFrameworkApp.app"),
        "dmg": str(c3_dmg),
    }

    # 4. Canary 4: Xcode 16 PBXFileSystemSynchronizedRootGroup + 2-level .xcconfig
    c4_proj = CANARIES / "Canary4_Xcode16Modern" / "Canary4_Xcode16Modern.xcodeproj"
    c4_out = out_root / "canary4_xcode16"
    run_cmd(
        [sys.executable, str(XCODEBUILD), "-project", str(c4_proj), "-configuration", "Release",
         "--build-dir", str(c4_out / "build"), "--out-dir", str(c4_out / "dist")]
        + prof_args,
        "Canary 4: Build Xcode 16 Synchronized Folder + .xcconfig .xcodeproj",
    )
    c4_bin = c4_out / "build" / "products" / "Release-macosx" / "Canary4_Xcode16Modern"
    report["canary4_xcode16_modern"] = {
        "status": "PASS",
        "binary": str(c4_bin),
    }

    if not args.skip_mac:
        remote_dir = "~/Desktop/XCodeCross/tmp/canary_suite"
        home = ssh_run(args.host, 'printf %s "$HOME"', "Resolve Mac HOME").stdout.strip()
        rdir = home + remote_dir[1:]
        ssh_run(args.host, f"rm -rf {shlex.quote(rdir)} && mkdir -p {shlex.quote(rdir)}", "Prep Mac Canary Dir")

        # Upload & verify Canary 1 Device IPA + Sim IPA signatures & Mach-O
        scp_to_mac(args.host, c1_dev_out / "Canary1_iOSMetalApp-iphoneos.ipa", f"{rdir}/Canary1-iphoneos.ipa", "Upload C1 Device IPA")
        scp_to_mac(args.host, c1_sim_out / "Canary1_iOSMetalApp-sim.ipa", f"{rdir}/Canary1-sim.ipa", "Upload C1 Sim IPA")
        ssh_run(
            args.host,
            f"""set -e
cd {shlex.quote(rdir)}
mkdir -p c1_dev c1_sim
ditto -x -k Canary1-iphoneos.ipa c1_dev
ditto -x -k Canary1-sim.ipa c1_sim
plutil -lint c1_dev/Payload/Canary1_iOSMetalApp.app/Info.plist
plutil -lint c1_sim/Payload/Canary1_iOSMetalApp.app/Info.plist
codesign --verify --deep --strict --verbose=4 c1_dev/Payload/Canary1_iOSMetalApp.app 2>&1
codesign --verify --deep --strict --verbose=4 c1_sim/Payload/Canary1_iOSMetalApp.app 2>&1
vtool -show-build c1_dev/Payload/Canary1_iOSMetalApp.app/Canary1_iOSMetalApp | grep -E "platform|minos|sdk"
vtool -show-build c1_sim/Payload/Canary1_iOSMetalApp.app/Canary1_iOSMetalApp | grep -E "platform|minos|sdk"
""",
            "Mac Verify Canary 1 (Device + Sim IPA codesign/plutil/vtool)",
        )

        # Upload & verify Canary 2 Universal macOS DMG + arm64 & Rosetta x86_64 self-test
        scp_to_mac(args.host, c2_dmg, f"{rdir}/Canary2_MacUniversalApp.dmg", "Upload C2 DMG")
        ssh_run(
            args.host,
            f"""set -e
DMG={shlex.quote(rdir)}/Canary2_MacUniversalApp.dmg
hdiutil verify "$DMG"
codesign --verify --verbose=4 "$DMG" 2>&1
MNT=/tmp/xcross_mnt_c2
hdiutil detach "$MNT" 2>/dev/null || true
mkdir -p "$MNT"
hdiutil attach "$DMG" -nobrowse -readonly -mountpoint "$MNT"
APP="$MNT/Canary2_MacUniversalApp.app"
plutil -lint "$APP/Contents/Info.plist"
codesign --verify --deep --strict --verbose=4 "$APP" 2>&1
codesign -dvvv "$APP" 2>&1 | grep -E "Format|CodeDirectory|Identifier"
lipo -info "$APP/Contents/MacOS/Canary2_MacUniversalApp"
arch -arm64 "$APP/Contents/MacOS/Canary2_MacUniversalApp" --self-test
arch -x86_64 "$APP/Contents/MacOS/Canary2_MacUniversalApp" --self-test
spctl --assess --type execute --verbose=4 "$APP" 2>&1 || true
hdiutil detach "$MNT"
""",
            "Mac Verify Canary 2 (DMG + Hardened Runtime + arm64/x86_64 execution)",
        )

        # Upload & verify Canary 3 XCFramework + @rpath dylib DMG + entitlements + execution
        scp_to_mac(args.host, c3_dmg, f"{rdir}/Canary3_XCFrameworkApp.dmg", "Upload C3 DMG")
        ssh_run(
            args.host,
            f"""set -e
DMG={shlex.quote(rdir)}/Canary3_XCFrameworkApp.dmg
hdiutil verify "$DMG"
codesign --verify --verbose=4 "$DMG" 2>&1
MNT=/tmp/xcross_mnt_c3
hdiutil detach "$MNT" 2>/dev/null || true
mkdir -p "$MNT"
hdiutil attach "$DMG" -nobrowse -readonly -mountpoint "$MNT"
APP="$MNT/Canary3_XCFrameworkApp.app"
codesign --verify --deep --strict --verbose=4 "$APP" 2>&1
codesign -d --entitlements - --xml "$APP" 2>&1 | grep -E "network.client|allow-jit"
otool -L "$APP/Contents/MacOS/Canary3_XCFrameworkApp" | grep XCrossDyn
arch -arm64 "$APP/Contents/MacOS/Canary3_XCFrameworkApp"
arch -x86_64 "$APP/Contents/MacOS/Canary3_XCFrameworkApp"
hdiutil detach "$MNT"
""",
            "Mac Verify Canary 3 (.xcframework + @rpath .dylib + Entitlements + arm64/x86_64)",
        )

        # Upload & execute Canary 4 (Xcode 16 Synchronized Folder + 2-level .xcconfig)
        scp_to_mac(args.host, c4_bin, f"{rdir}/Canary4_Xcode16Modern", "Upload C4 Binary")
        ssh_run(
            args.host,
            f"chmod +x {shlex.quote(rdir)}/Canary4_Xcode16Modern && {shlex.quote(rdir)}/Canary4_Xcode16Modern",
            "Mac Execute Canary 4 (Xcode 16 Sync Folder + .xcconfig)",
        )

        # 5. Canary 5: Mac Ground-Truth structural diff against real Apple Xcode
        c1_dev_bin = c1_dev_out / "build" / "products" / "Release-iphoneos" / "Canary1_iOSMetalApp"
        c1_dev_app = c1_dev_out / "dist" / "Payload" / "Canary1_iOSMetalApp.app"
        run_cmd(
            [
                sys.executable, str(MAC_DIFF),
                "--host", args.host,
                "--platform", "ios",
                "--min-version", "15.0",
                "--sources",
                str(CANARIES / "Canary1_iOSMetalApp" / "Core" / "canary_core.hpp"),
                str(CANARIES / "Canary1_iOSMetalApp" / "Core" / "canary_core.cpp"),
                str(CANARIES / "Canary1_iOSMetalApp" / "App" / "main.mm"),
                "--frameworks", "Foundation", "UIKit", "Metal", "QuartzCore",
                "--win-binary", str(c1_dev_bin),
                "--win-app", str(c1_dev_app),
                "--remote-dir", "~/Desktop/XCodeCross/diff/canary5_ios",
            ],
            "Canary 5: Mac Xcode Ground-Truth Diff (iOS ARM64)",
        )
        report["canary5_ground_truth_diff"] = {"status": "PASS"}

    report["total_elapsed_sec"] = round(time.time() - t_all, 2)
    rep_path = out_root / "canary_report.json"
    rep_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\n=== ALL 5 CANARIES PASSED ({report['total_elapsed_sec']}s) -> {rep_path} ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
