#!/usr/bin/env python3
"""
XCodeCross Mac Ground-Truth Comparator & Live Runner (over SSH to Mac mini)

Compares a Windows cross-compiled Apple Mach-O / .app against an Apple Xcode
reference build compiled from the exact same sources on macmini:
  1. Mach-O header & architecture (file, lipo -info)
  2. LC_BUILD_VERSION (vtool -show)
  3. Linked shared libraries / frameworks (otool -L)
  4. Key Load Commands (otool -l filtered)
  5. Undefined external symbol set diff (nm -u)
  6. Official Apple code signature verification (codesign --verify --deep --strict --verbose=4)
  7. Info.plist validation (plutil -lint)
  8. Optional direct execution on Mac ARM64 hardware (--run-on-mac for macOS binaries)
"""

from __future__ import annotations

import argparse
import difflib
import os
import shlex
import subprocess
import sys
from pathlib import Path


def ssh_run(host: str, script: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["ssh", "-o", "BatchMode=yes", host, script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def scp_to_mac(host: str, local_path: Path, remote_path: str) -> None:
    cmd = ["scp", "-o", "BatchMode=yes"]
    if local_path.is_dir():
        cmd.append("-r")
    cmd += [str(local_path), f"{host}:{remote_path}"]
    subprocess.run(cmd, check=True)


def print_diff(title: str, mac_text: str, win_text: str) -> bool:
    mac_lines = [l.rstrip() for l in mac_text.splitlines()]
    win_lines = [l.rstrip() for l in win_text.splitlines()]
    diff = list(difflib.unified_diff(mac_lines, win_lines, fromfile=f"MacRef:{title}", tofile=f"WinCross:{title}", lineterm=""))
    if not diff:
        print(f"  [MATCH] {title}: 100% identical")
        return True
    print(f"  [DIFF ] {title}:")
    for line in diff[:80]:
        print("    " + line)
    if len(diff) > 80:
        print(f"    ... ({len(diff) - 80} more lines)")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare Windows cross-compiled Apple binary/app with Mac Xcode Ground Truth")
    parser.add_argument("--host", default="macmini")
    parser.add_argument("--platform", choices=["ios", "macos"], required=True)
    parser.add_argument("--min-version", default="15.0")
    parser.add_argument("--sources", nargs="+", required=True, type=Path, help="Source files to build on Mac for Ground Truth")
    parser.add_argument("--frameworks", nargs="*", default=[], help="Apple frameworks to link on Mac Ground Truth")
    parser.add_argument("--cxx-std", default="c++20")
    parser.add_argument("--win-binary", required=True, type=Path, help="Windows cross-compiled Mach-O binary")
    parser.add_argument("--win-app", type=Path, default=None, help="Optional Windows packaged & signed .app bundle")
    parser.add_argument("--run-on-mac", action="store_true", help="Execute the Windows-compiled macOS binary on Mac hardware")
    parser.add_argument("--remote-dir", default="~/Desktop/XCodeCross/diff")
    args = parser.parse_args()

    sdk_flag = "iphoneos" if args.platform == "ios" else "macosx"
    min_flag = f"-miphoneos-version-min={args.min_version}" if args.platform == "ios" else f"-mmacosx-version-min={args.min_version}"
    bin_name = args.win_binary.name

    # Resolve ~/... on remote host so shlex.quote never breaks tilde expansion
    remote_dir = args.remote_dir
    if remote_dir.startswith("~/"):
        home = ssh_run(args.host, "printf %s \"$HOME\"").stdout.strip()
        remote_dir = home + remote_dir[1:]

    print(f"=== XCodeCross Mac Ground-Truth Diff ({args.platform}, host={args.host}) ===")
    ssh_run(args.host, f"rm -rf {shlex.quote(remote_dir)} && mkdir -p {shlex.quote(remote_dir)}/src {shlex.quote(remote_dir)}/win {shlex.quote(remote_dir)}/mac")

    # Upload sources + headers; only pass compilable translation units to clang++
    remote_srcs = []
    for s in args.sources:
        scp_to_mac(args.host, s, f"{remote_dir}/src/{s.name}")
        if s.suffix.lower() in {".c", ".cc", ".cpp", ".cxx", ".m", ".mm"}:
            remote_srcs.append(f"{remote_dir}/src/{s.name}")

    remote_win_bin = f"{remote_dir}/win/{bin_name}"
    scp_to_mac(args.host, args.win_binary, remote_win_bin)
    ssh_run(args.host, f"chmod +x {shlex.quote(remote_win_bin)}")

    remote_win_app = None
    if args.win_app and args.win_app.exists():
        scp_to_mac(args.host, args.win_app, f"{remote_dir}/win/")
        remote_win_app = f"{remote_dir}/win/{args.win_app.name}"
        ssh_run(args.host, f"chmod +x {shlex.quote(remote_win_app)}/{shlex.quote(args.win_app.stem)} 2>/dev/null || true")

    # Build Ground Truth on Mac using real Apple Xcode clang++
    fw_flags = " ".join(f"-framework {shlex.quote(fw)}" for fw in args.frameworks)
    remote_mac_bin = f"{remote_dir}/mac/{bin_name}"
    src_str = " ".join(shlex.quote(s) for s in remote_srcs)
    build_cmd = (
        f"xcrun -sdk {sdk_flag} clang++ -arch arm64 {min_flag} "
        f"-I {shlex.quote(remote_dir + '/src')} "
        f"-std={args.cxx_std} -fobjc-arc -O2 {src_str} {fw_flags} -o {shlex.quote(remote_mac_bin)}"
    )
    print(f"[mac-build] {build_cmd}")
    build_res = ssh_run(args.host, build_cmd, check=False)
    if build_res.returncode != 0:
        print(f"[FAIL] Mac Ground Truth build failed:\n{build_res.stderr}", file=sys.stderr)
        return 1

    # Collect Mach-O inspection metrics on Mac for both MacRef & WinCross
    inspect_script = f"""
set -e
MAC_BIN={shlex.quote(remote_mac_bin)}
WIN_BIN={shlex.quote(remote_win_bin)}

echo "===FILE_MAC==="
file "$MAC_BIN" | sed "s|$MAC_BIN|BIN|g"
echo "===FILE_WIN==="
file "$WIN_BIN" | sed "s|$WIN_BIN|BIN|g"

echo "===VTOOL_MAC==="
vtool -show-build "$MAC_BIN" | grep -E "platform|minos|sdk|ntools|tool "
echo "===VTOOL_WIN==="
vtool -show-build "$WIN_BIN" | grep -E "platform|minos|sdk|ntools|tool "

echo "===DYLIBS_MAC==="
otool -L "$MAC_BIN" | tail -n +2 | awk '{{print $1}}' | sort
echo "===DYLIBS_WIN==="
otool -L "$WIN_BIN" | tail -n +2 | awk '{{print $1}}' | sort

echo "===NM_U_MAC==="
nm -u "$MAC_BIN" | sort -u
echo "===NM_U_WIN==="
nm -u "$WIN_BIN" | sort -u

echo "===LC_TYPES_MAC==="
otool -l "$MAC_BIN" | grep "      cmd LC_" | sort | uniq -c
echo "===LC_TYPES_WIN==="
otool -l "$WIN_BIN" | grep "      cmd LC_" | sort | uniq -c
"""
    ins = ssh_run(args.host, inspect_script)
    sections: dict[str, str] = {}
    cur_key = None
    buf: list[str] = []
    for line in ins.stdout.splitlines():
        if line.startswith("===") and line.endswith("==="):
            if cur_key is not None:
                sections[cur_key] = "\n".join(buf)
            cur_key = line.strip("=")
            buf = []
        else:
            buf.append(line)
    if cur_key is not None:
        sections[cur_key] = "\n".join(buf)

    print("\n--- Binary Structural Comparison ---")
    print_diff("file", sections.get("FILE_MAC", ""), sections.get("FILE_WIN", ""))
    print_diff("vtool (LC_BUILD_VERSION)", sections.get("VTOOL_MAC", ""), sections.get("VTOOL_WIN", ""))
    print_diff("otool -L (dylibs)", sections.get("DYLIBS_MAC", ""), sections.get("DYLIBS_WIN", ""))
    print_diff("otool -l (load commands)", sections.get("LC_TYPES_MAC", ""), sections.get("LC_TYPES_WIN", ""))
    print_diff("nm -u (undefined symbols)", sections.get("NM_U_MAC", ""), sections.get("NM_U_WIN", ""))

    rc = 0

    # Verify code signature on Mac using Apple's official codesign!
    if remote_win_app:
        print("\n--- Official Apple codesign & plutil Verification (.app bundle) ---")
        v_app = ssh_run(
            args.host,
            f"plutil -lint {shlex.quote(remote_win_app)}/Info.plist && "
            f"codesign --verify --deep --strict --verbose=4 {shlex.quote(remote_win_app)} 2>&1 && "
            f"codesign -dvvv {shlex.quote(remote_win_app)} 2>&1",
            check=False,
        )
        print(v_app.stdout)
        if v_app.stderr:
            print(v_app.stderr)
        if v_app.returncode != 0:
            print("[FAIL] Apple codesign/plutil verification failed on WinCross .app!")
            rc = 1
        else:
            print("[OK] Apple codesign --verify --deep --strict PASSED on Windows-signed .app!")
    else:
        print("\n--- Official Apple codesign Verification (standalone binary) ---")
        v_bin = ssh_run(
            args.host,
            f"codesign --verify --strict --verbose=4 {shlex.quote(remote_win_bin)} 2>&1 && "
            f"codesign -dvvv {shlex.quote(remote_win_bin)} 2>&1",
            check=False,
        )
        print(v_bin.stdout)
        if v_bin.returncode != 0:
            print(f"[INFO] Standalone binary codesign status (rc={v_bin.returncode}): {v_bin.stderr}")
        else:
            print("[OK] Apple codesign --verify --strict PASSED on Windows-signed binary!")

    # Optional: Execute BOTH MacRef and WinCross on real Apple Silicon hardware!
    if args.run_on_mac and args.platform == "macos":
        print("\n--- Live Execution on Mac ARM64 Hardware ---")
        run_mac = ssh_run(args.host, shlex.quote(remote_mac_bin), check=False)
        run_win = ssh_run(args.host, shlex.quote(remote_win_bin), check=False)
        print(f"[MacRef   exit={run_mac.returncode}]\n{run_mac.stdout.strip()}")
        if run_mac.stderr.strip():
            print(f"[MacRef   stderr] {run_mac.stderr.strip()}")
        print(f"[WinCross exit={run_win.returncode}]\n{run_win.stdout.strip()}")
        if run_win.stderr.strip():
            print(f"[WinCross stderr] {run_win.stderr.strip()}")
        if run_win.returncode != 0:
            print("[FAIL] WinCross binary crashed or returned non-zero on Mac hardware!")
            rc = 1
        elif run_mac.stdout.strip() == run_win.stdout.strip():
            print("[OK] WinCross ARM64 binary executed on Mac hardware with IDENTICAL output to Apple Xcode!")
        else:
            print("[WARN] WinCross binary ran with exit=0, stdout differs slightly from MacRef (check above).")

    return rc


if __name__ == "__main__":
    raise SystemExit(main())
