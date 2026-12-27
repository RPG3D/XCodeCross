#!/usr/bin/env python3
"""
XCodeCross End-to-End iOS Simulator Test Runner (Windows -> Mac via SSH + TigerVNC GUI)

Uploads a Windows-built `.ipa` to `~/Desktop/XCodeCross/sim-test/` on Mac,
unzips `Payload/<App>.app`, verifies codesign + Info.plist + Mach-O platform,
boots an Apple Silicon iOS Simulator device, opens `Simulator.app` visibly on
the Mac desktop (viewable via TigerVNC), installs the `.app` via `xcrun simctl`,
launches it, verifies it stays alive, collects stdout/stderr/crash logs, and
captures a live Simulator framebuffer screenshot back to Windows.
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path


def run_ssh(host: str, script: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["ssh", "-o", "BatchMode=yes", host, script],
        capture_output=True,
        text=True,
        check=check,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Test a Windows-built .ipa in Mac iOS Simulator")
    parser.add_argument("--ipa", required=True, type=Path, help="Local Windows .ipa file path")
    parser.add_argument("--bundle-id", required=True, help="CFBundleIdentifier of the app")
    parser.add_argument("--app-name", default=None, help="Expected .app bundle stem (default: inferred from ipa)")
    parser.add_argument("--host", default="macmini", help="SSH host for Mac")
    parser.add_argument("--remote-dir", default="~/Desktop/XCodeCross/sim-test", help="Remote work dir on Mac")
    parser.add_argument("--device-name", default="XCross-iPhone", help="Simulator device name to reuse/create")
    parser.add_argument("--wait-seconds", type=int, default=8, help="Seconds to let app run before health check & screenshot")
    parser.add_argument("--screenshot-out", type=Path, default=None, help="Local Windows path to pull screenshot PNG")
    parser.add_argument("--launch-arg", action="append", default=[], help="Extra command-line arguments passed to app")
    args = parser.parse_args()

    if not args.ipa.exists():
        print(f"[FAIL] IPA not found: {args.ipa}", file=sys.stderr)
        return 1

    home = run_ssh(args.host, 'printf %s "$HOME"').stdout.strip()
    remote_dir = home + args.remote_dir[1:] if args.remote_dir.startswith("~/") else args.remote_dir
    remote_ipa = f"{remote_dir}/{args.ipa.name}"

    print(f"=== [1/5] Uploading {args.ipa.name} to {args.host}:{remote_dir} ===")
    run_ssh(args.host, f'mkdir -p "{remote_dir}"')
    subprocess.run(["scp", "-o", "BatchMode=yes", str(args.ipa), f"{args.host}:{remote_ipa}"], check=True)

    app_name = args.app_name or args.ipa.stem.replace("-iphonesimulator", "").replace("-iphoneos", "")
    launch_args_str = " ".join(shlex.quote(a) for a in args.launch_arg)

    remote_script = f'''
set -e
WORKDIR={shlex.quote(remote_dir)}
IPA={shlex.quote(remote_ipa)}
BUNDLE_ID={shlex.quote(args.bundle_id)}
DEV_NAME={shlex.quote(args.device_name)}
WAIT_SEC={args.wait_seconds}

rm -rf "$WORKDIR/extracted"
mkdir -p "$WORKDIR/extracted"
unzip -q -o "$IPA" -d "$WORKDIR/extracted"
APP_PATH=$(find "$WORKDIR/extracted/Payload" -maxdepth 1 -name "*.app" | head -n 1)
if [ -z "$APP_PATH" ]; then
  echo "[FAIL] No .app found inside IPA Payload/"
  exit 1
fi
APP_BASE=$(basename "$APP_PATH" .app)
echo "=== [2/5] Verifying extracted $APP_PATH ==="
file "$APP_PATH/$APP_BASE"
vtool -show-build "$APP_PATH/$APP_BASE" || true
plutil -lint "$APP_PATH/Info.plist"
codesign --verify --deep --strict --verbose=2 "$APP_PATH"

echo "=== [3/5] Ensuring iOS Simulator runtime & device ==="
RUNTIME_ID=$(xcrun simctl list runtimes --json | python3 -c "
import json, sys
d = json.load(sys.stdin)
rts = [r for r in d.get('runtimes', []) if r.get('isAvailable') and 'iOS' in r.get('name', '')]
print(rts[-1]['identifier'] if rts else '')
")
if [ -z "$RUNTIME_ID" ]; then
  echo "[FAIL] No available iOS Simulator runtime on Mac!"
  xcrun simctl list runtimes
  exit 2
fi
echo "Using Runtime: $RUNTIME_ID"

UDID=$(xcrun simctl list devices --json | DEV_NAME="$DEV_NAME" python3 -c "
import json, os, sys
d = json.load(sys.stdin)
target_name = os.environ['DEV_NAME']
for rt, devs in d.get('devices', {{}}).items():
    for dev in devs:
        if dev.get('isAvailable') and dev.get('state') == 'Booted':
            print(dev['udid']); sys.exit(0)
for rt, devs in d.get('devices', {{}}).items():
    for dev in devs:
        if dev.get('isAvailable') and dev.get('name') == target_name:
            print(dev['udid']); sys.exit(0)
for rt, devs in d.get('devices', {{}}).items():
    for dev in devs:
        if dev.get('isAvailable') and 'iPhone' in dev.get('name', ''):
            print(dev['udid']); sys.exit(0)
")
if [ -z "$UDID" ]; then
  DEV_TYPE=$(xcrun simctl list devicetypes --json | python3 -c "
import json, sys
d = json.load(sys.stdin)
types = [t for t in d.get('devicetypes', []) if 'iPhone' in t.get('name', '')]
preferred = [t for t in types if any(k in t['name'] for k in ['iPhone 16', 'iPhone 17', 'iPhone 15'])]
pick = preferred[0] if preferred else types[0]
print(pick['identifier'])
")
  echo "Creating simulator '$DEV_NAME' ($DEV_TYPE / $RUNTIME_ID)..."
  UDID=$(xcrun simctl create "$DEV_NAME" "$DEV_TYPE" "$RUNTIME_ID")
fi
echo "Target Simulator UDID: $UDID"

STATE=$(xcrun simctl list devices | grep "$UDID" | grep -o "(Booted)" || true)
if [ -z "$STATE" ]; then
  echo "Booting simulator $UDID..."
  xcrun simctl boot "$UDID" || true
fi
xcrun simctl bootstatus "$UDID" -b
# Open Simulator GUI visibly on Mac desktop (viewable via TigerVNC)
open -a Simulator --args -CurrentDeviceUDID "$UDID" || open -a Simulator || true
sleep 2

echo "=== [4/5] Installing & launching $BUNDLE_ID on Simulator ==="
xcrun simctl terminate "$UDID" "$BUNDLE_ID" 2>/dev/null || true
xcrun simctl uninstall "$UDID" "$BUNDLE_ID" 2>/dev/null || true
xcrun simctl install "$UDID" "$APP_PATH"

STDOUT_LOG="$WORKDIR/app_stdout.log"
STDERR_LOG="$WORKDIR/app_stderr.log"
rm -f "$STDOUT_LOG" "$STDERR_LOG"
LAUNCH_OUT=$(xcrun simctl launch --stdout="$STDOUT_LOG" --stderr="$STDERR_LOG" "$UDID" "$BUNDLE_ID" {launch_args_str})
echo "Launch result: $LAUNCH_OUT"
APP_PID=$(echo "$LAUNCH_OUT" | awk '{{print $2}}')
echo "App PID: $APP_PID"

sleep "$WAIT_SEC"

echo "=== [5/5] Health check, screenshot & logs ==="
if ps -p "$APP_PID" >/dev/null 2>&1; then
  echo "PROCESS_ALIVE=YES (PID=$APP_PID)"
else
  echo "PROCESS_ALIVE=NO (PID=$APP_PID exited)"
fi

SHOT="$WORKDIR/sim_screenshot.png"
xcrun simctl io "$UDID" screenshot "$SHOT"
ls -lh "$SHOT"

echo "--- APP STDOUT (tail 40) ---"
tail -n 40 "$STDOUT_LOG" 2>/dev/null || true
echo "--- APP STDERR (tail 40) ---"
tail -n 40 "$STDERR_LOG" 2>/dev/null || true

echo "--- RECENT CRASH REPORTS ---"
ls -lt ~/Library/Logs/DiagnosticReports/*"$(basename "$APP_BASE")"* 2>/dev/null | head -n 3 || echo "(none)"

echo "--- UNIFIED LOG (process, last 2m) ---"
xcrun simctl spawn "$UDID" log show --last 2m --style compact --predicate "process == \"$APP_BASE\"" 2>/dev/null | tail -n 120 > "$WORKDIR/unified_log_tail.txt" || true
tail -n 60 "$WORKDIR/unified_log_tail.txt" || true

echo "--- APP CONTAINER LOGS ---"
DATA_DIR=$(xcrun simctl get_app_container "$UDID" "$BUNDLE_ID" data 2>/dev/null || true)
if [ -n "$DATA_DIR" ]; then
  find "$DATA_DIR" -name "*.log" -type f 2>/dev/null | head -n 10
  LATEST_LOG=$(find "$DATA_DIR" -name "*.log" -type f 2>/dev/null | head -n 1 || true)
  if [ -n "$LATEST_LOG" ]; then
    tail -n 80 "$LATEST_LOG" > "$WORKDIR/engine_log_tail.txt" 2>/dev/null || true
    tail -n 40 "$LATEST_LOG" || true
  fi
fi

if ! ps -p "$APP_PID" >/dev/null 2>&1; then
  exit 3
fi
'''

    res = run_ssh(args.host, remote_script, check=False)
    open(str(args.screenshot_out) + ".remote.txt", "w", encoding="utf-8").write(res.stdout) if args.screenshot_out else None
    print(res.stdout)
    if res.stderr:
        print(res.stderr, file=sys.stderr)

    if args.screenshot_out:
        args.screenshot_out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["scp", "-o", "BatchMode=yes", f"{args.host}:{remote_dir}/sim_screenshot.png", str(args.screenshot_out)],
            check=False,
        )
        if args.screenshot_out.exists():
            print(f"[OK] Saved live Simulator screenshot: {args.screenshot_out}")

    return res.returncode


if __name__ == "__main__":
    raise SystemExit(main())
