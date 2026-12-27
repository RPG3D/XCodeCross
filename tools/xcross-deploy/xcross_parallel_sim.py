#!/usr/bin/env python3
"""Parallel-safe iOS Simulator smoke / soak runner for XCodeCross lanes.

Every run is bound to an explicit --lane or --udid. It never auto-selects the
first Booted device and never touches the protected user device UDID
9F85E5B9-C9B8-47F5-87A3-B6164FD8D5CB.

Multiple processes may upload/run concurrently:
  - Identical IPA content (sha256) is uploaded to a shared Mac cache at most once
    (atomic remote mkdir lock + atomic rename after scp).
  - Each lane+run_id gets an isolated Mac work directory and app log files.
  - All ssh/scp and remote subprocess calls carry timeouts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

LANES = {
    "lane0": "5EC0D49B-BC37-4046-BF8C-FE3939289DDE",
    "lane1": "9DEE4818-3323-46A9-A394-4E07A34B08AF",
    "lane2": "A4C34B16-ACC7-4EB6-BC79-5F4D56899D2B",
    "lane3": "CC15E30C-5406-462A-A379-3285F79869BF",
}
PROTECTED_UDIDS = {"9F85E5B9-C9B8-47F5-87A3-B6164FD8D5CB"}

REMOTE_PY = r'''
import json, os, plistlib, shutil, signal, subprocess, sys, time

def run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return p.returncode, p.stdout.decode('utf-8', 'replace'), p.stderr.decode('utf-8', 'replace')
    except subprocess.TimeoutExpired as e:
        return -998, (e.stdout or b'').decode('utf-8', 'replace') if isinstance(e.stdout, bytes) else str(e.stdout or ''), 'TIMEOUT'

def sh(cmd, timeout=60):
    return run(['/bin/bash', '-lc', cmd], timeout=timeout)

def info_plist_of(ipa_path):
    import zipfile
    with zipfile.ZipFile(ipa_path, 'r') as zf:
        plists = [n for n in zf.namelist() if n.startswith('Payload/') and n.count('/') == 2 and n.endswith('.app/Info.plist')]
        if not plists:
            return None, None
        d = plistlib.loads(zf.read(plists[0]))
        return d.get('CFBundleIdentifier'), d.get('CFBundleExecutable')

mode = sys.argv[1]
args = json.loads(sys.argv[2])

if mode == 'check_cache':
    p = args['remote_ipa']
    ok = os.path.isfile(p) and os.path.getsize(p) == args['size']
    print(json.dumps({'ok': ok, 'size': os.path.getsize(p) if os.path.exists(p) else 0}))
    sys.exit(0)

if mode == 'try_lock':
    lp = args['lock_dir']
    try:
        os.makedirs(os.path.dirname(lp), exist_ok=True)
        os.mkdir(lp)
        print(json.dumps({'locked': True}))
    except FileExistsError:
        print(json.dumps({'locked': False}))
    sys.exit(0)

if mode == 'finalize_cache':
    part, dst, lp = args['part'], args['dst'], args['lock_dir']
    rc, out, err = run(['/bin/mv', '-f', part, dst], timeout=60)
    try: os.rmdir(lp)
    except Exception: pass
    print(json.dumps({'ok': rc == 0 and os.path.exists(dst), 'rc': rc, 'err': err}))
    sys.exit(0 if rc == 0 else 1)

if mode == 'clean_stale_lock':
    # Only remove lock dir if it is older than 20 minutes
    lp = args['lock_dir']
    try:
        if time.time() - os.path.getmtime(lp) > 1200:
            os.rmdir(lp)
    except Exception:
        pass
    print(json.dumps({'ok': True}))
    sys.exit(0)

if mode == 'prepare':
    udid = args['udid']
    wd = args['work_dir']
    os.makedirs(wd, exist_ok=True)
    rc, out, err = run(['xcrun', 'simctl', 'list', 'devices', '-j'], timeout=30)
    devs = json.loads(out).get('devices', {})
    state = None
    for rt, lst in devs.items():
        for d in lst:
            if d.get('udid') == udid:
                state = d.get('state')
    if state is None:
        print(json.dumps({'ok': False, 'stage': 'find_device', 'error': 'UDID not found: ' + udid}))
        sys.exit(2)
    if state != 'Booted':
        run(['xcrun', 'simctl', 'boot', udid], timeout=90)
        rc2, out2, err2 = run(['xcrun', 'simctl', 'bootstatus', udid, '-b'], timeout=240)
        if rc2 != 0:
            print(json.dumps({'ok': False, 'stage': 'bootstatus', 'error': err2[-500:]}))
            sys.exit(2)
    if not args.get('no_gui'):
        run(['open', '-a', 'Simulator', '--args', '-CurrentDeviceUDID', udid], timeout=20)

    ext = os.path.join(wd, 'extracted')
    if os.path.exists(ext):
        shutil.rmtree(ext, ignore_errors=True)
    os.makedirs(ext, exist_ok=True)
    rc, out, err = run(['ditto', '-x', '-k', args['remote_ipa'], ext], timeout=180)
    if rc != 0:
        run(['unzip', '-q', '-o', args['remote_ipa'], '-d', ext], timeout=180)
    payload_dir = os.path.join(ext, 'Payload')
    apps = [os.path.join(payload_dir, x) for x in os.listdir(payload_dir) if x.endswith('.app')] if os.path.isdir(payload_dir) else []
    if not apps:
        print(json.dumps({'ok': False, 'stage': 'extract', 'error': 'No .app in IPA Payload'}))
        sys.exit(2)
    app_path = apps[0]
    with open(os.path.join(app_path, 'Info.plist'), 'rb') as fp:
        pl = plistlib.load(fp)
    bundle_id = pl['CFBundleIdentifier']
    app_exec = pl['CFBundleExecutable']
    if args.get('bundle_id') and args['bundle_id'] != bundle_id:
        print(json.dumps({'ok': False, 'stage': 'bundle_mismatch', 'error': f"expected {args['bundle_id']} got {bundle_id}"}))
        sys.exit(2)
    rc_cs, out_cs, err_cs = run(['codesign', '--verify', '--deep', '--strict', app_path], timeout=90)
    diag_dir = os.path.expanduser('~/Library/Logs/DiagnosticReports')
    before_ips = []
    try:
        before_ips = [os.path.join(diag_dir, x) for x in os.listdir(diag_dir) if x.endswith('.ips')]
    except Exception:
        pass
    json.dump(sorted(set(before_ips)), open(os.path.join(wd, 'before_ips.json'), 'w'))
    run(['xcrun', 'simctl', 'terminate', udid, bundle_id], timeout=30)
    if args.get('clean_install'):
        run(['xcrun', 'simctl', 'uninstall', udid, bundle_id], timeout=60)
    rc_in, out_in, err_in = run(['xcrun', 'simctl', 'install', udid, app_path], timeout=240)
    if rc_in != 0:
        print(json.dumps({'ok': False, 'stage': 'install', 'error': (err_in or out_in)[-800:]}))
        sys.exit(2)

    stdout_log = os.path.join(wd, 'app_stdout.log')
    stderr_log = os.path.join(wd, 'app_stderr.log')
    for f in (stdout_log, stderr_log):
        if os.path.exists(f): os.unlink(f)
    cmd = ['xcrun', 'simctl', 'launch', f'--stdout={stdout_log}', f'--stderr={stderr_log}', udid, bundle_id] + list(args.get('launch_args') or [])
    rc_l, out_l, err_l = run(cmd, timeout=90)
    pid = None
    if rc_l == 0 and ':' in out_l:
        try: pid = int(out_l.strip().split(':')[-1].strip())
        except Exception: pid = None
    if not pid:
        print(json.dumps({'ok': False, 'stage': 'launch', 'error': (out_l + ' ' + err_l)[-800:], 'rc': rc_l}))
        sys.exit(2)
    since = time.time()
    json.dump({'pid': pid, 'bundle_id': bundle_id, 'app_exec': app_exec, 'since_epoch': since, 'app_path': app_path}, open(os.path.join(wd, 'run_state.json'), 'w'))
    print(json.dumps({'ok': True, 'pid': pid, 'bundle_id': bundle_id, 'app_exec': app_exec, 'since_epoch': since, 'codesign_rc': rc_cs, 'codesign_err': err_cs[-300:]}))
    sys.exit(0)

if mode == 'attach':
    udid = args['udid']
    wd = args['work_dir']
    bundle_id = args['bundle_id']
    os.makedirs(wd, exist_ok=True)
    rc_ls, out_ls, _ = run(['xcrun', 'simctl', 'list', 'devices', '-j'], timeout=30)
    state = None
    try:
        devs = json.loads(out_ls).get('devices', {})
        for rt, lst in devs.items():
            for d in lst:
                if d.get('udid') == udid:
                    state = d.get('state')
    except Exception:
        pass
    if state != 'Booted':
        print(json.dumps({'ok': False, 'stage': 'attach', 'error': f'device not Booted: state={state}'}))
        sys.exit(2)
    rc_c, out_c, err_c = run(['xcrun', 'simctl', 'get_app_container', udid, bundle_id, 'app'], timeout=30)
    if rc_c != 0:
        print(json.dumps({'ok': False, 'stage': 'attach', 'error': 'app not installed: ' + (err_c or out_c)[-300:]}))
        sys.exit(2)
    app_path = out_c.strip()
    app_exec = bundle_id
    try:
        with open(os.path.join(app_path, 'Info.plist'), 'rb') as fp:
            app_exec = plistlib.load(fp)['CFBundleExecutable']
    except Exception:
        pass
    stdout_log = os.path.join(wd, 'app_stdout.log')
    stderr_log = os.path.join(wd, 'app_stderr.log')
    target_bin = (app_path + '/' + app_exec).lower()
    pid = None
    rc_p, out_p, _ = run(['ps', '-axo', 'pid=,comm='], timeout=15)
    for line in out_p.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[1].strip().lower() == target_bin:
            try:
                pid = int(parts[0])
                break
            except Exception:
                pass
    launched_new = False
    diag_dir = os.path.expanduser('~/Library/Logs/DiagnosticReports')
    before_set = set()
    try:
        before_set = set(os.path.join(diag_dir, x) for x in os.listdir(diag_dir) if x.endswith('.ips'))
    except Exception:
        pass
    json.dump(sorted(before_set), open(os.path.join(wd, 'before_ips.json'), 'w'))
    if not pid:
        cmd = ['xcrun', 'simctl', 'launch', f'--stdout={stdout_log}', f'--stderr={stderr_log}', udid, bundle_id] + list(args.get('launch_args') or [])
        rc_l, out_l, err_l = run(cmd, timeout=90)
        if rc_l == 0 and ':' in out_l:
            try:
                pid = int(out_l.strip().split(':')[-1].strip())
                launched_new = True
            except Exception:
                pass
        if not pid:
            print(json.dumps({'ok': False, 'stage': 'attach_launch', 'error': (out_l + ' ' + err_l)[-500:]}))
            sys.exit(2)
    since = time.time()
    json.dump({'pid': pid, 'bundle_id': bundle_id, 'app_exec': app_exec, 'since_epoch': since, 'app_path': app_path}, open(os.path.join(wd, 'run_state.json'), 'w'))
    print(json.dumps({'ok': True, 'pid': pid, 'bundle_id': bundle_id, 'app_exec': app_exec, 'since_epoch': since, 'codesign_rc': 0, 'attached_existing': not launched_new}))
    sys.exit(0)

if mode == 'sample':
    wd = args['work_dir']
    st = json.load(open(os.path.join(wd, 'run_state.json')))
    pid = st['pid']
    rc_ps, out_ps, _ = run(['ps', '-p', str(pid), '-o', 'pid=,etime=,%cpu=,rss='], timeout=15)
    alive = False
    etime = ''
    cpu = 0.0
    rss_mb = 0.0
    if rc_ps == 0 and out_ps.strip():
        parts = out_ps.strip().split()
        if len(parts) >= 4:
            alive = True
            etime = parts[1]
            try: cpu = float(parts[2])
            except Exception: cpu = 0.0
            try: rss_mb = round(int(parts[3]) / 1024.0, 1)
            except Exception: rss_mb = 0.0
    stderr_log = os.path.join(wd, 'app_stderr.log')
    stderr_size = os.path.getsize(stderr_log) if os.path.exists(stderr_log) else 0
    tail = []
    if os.path.exists(stderr_log):
        try:
            rc_t, out_t, _ = run(['tail', '-n', '20', stderr_log], timeout=15)
            tail = [l[:300] for l in out_t.splitlines()[-20:]]
        except Exception:
            pass
    before_set = set()
    try: before_set = set(json.load(open(os.path.join(wd, 'before_ips.json'))))
    except Exception: pass
    new_ips = []
    diag_dir = os.path.expanduser('~/Library/Logs/DiagnosticReports')
    try:
        for fn in os.listdir(diag_dir):
            if not fn.endswith('.ips'): continue
            full = os.path.join(diag_dir, fn)
            if full in before_set: continue
            if os.path.getmtime(full) >= st['since_epoch'] - 2.0:
                new_ips.append(full)
    except Exception:
        pass
    new_ips.sort(key=lambda p: os.path.getmtime(p))
    crash_brief = ''
    app_hits = []
    exec_base = st['app_exec']
    for p in new_ips:
        try:
            if exec_base[:10].lower() in os.path.basename(p).lower() or len(new_ips) <= 3:
                with open(p, 'r', encoding='utf-8', errors='replace') as f:
                    txt = f.read(4000)
                if exec_base[:8].lower() in txt.lower():
                    app_hits.append(p)
                    if not crash_brief:
                        lines = [l.strip() for l in txt.splitlines() if l.strip()][:25]
                        crash_brief = ' | '.join(lines)[:2000]
        except Exception:
            pass
    mem_free_pct = None
    rc_mp, out_mp, _ = run(['memory_pressure'], timeout=10)
    if rc_mp == 0:
        import re
        m = re.search(r'free percentage:\s*(\d+)%', out_mp)
        if m: mem_free_pct = int(m.group(1))
    shot_remote = None
    if args.get('screenshot'):
        shot_remote = os.path.join(wd, 'shot_latest.png')
        rc_s, _, err_s = run(['xcrun', 'simctl', 'io', args['udid'], 'screenshot', shot_remote], timeout=45)
        if rc_s != 0:
            shot_remote = None
    print(json.dumps({
        'ok': True, 't': round(time.time() - st['since_epoch'], 2), 'alive': alive,
        'etime': etime, 'cpu_pct': cpu, 'rss_mb': rss_mb,
        'stderr_size': stderr_size, 'stderr_tail': tail,
        'new_ips_all': [os.path.basename(x) for x in new_ips],
        'app_crash_ips': [os.path.basename(x) for x in app_hits],
        'crash_brief': crash_brief,
        'mem_free_pct': mem_free_pct, 'shot_remote': shot_remote,
    }))
    sys.exit(0)

if mode == 'terminate':
    udid = args['udid']
    bundle_id = args['bundle_id']
    rc, out, err = run(['xcrun', 'simctl', 'terminate', udid, bundle_id], timeout=30)
    print(json.dumps({'ok': True, 'rc': rc}))
    sys.exit(0)

print(json.dumps({'ok': False, 'error': 'unknown mode ' + mode}))
sys.exit(2)
'''


def decode(b: bytes) -> str:
    return b.decode("utf-8", errors="replace")


def run_local(cmd: list[str], timeout: int, input_data: bytes | None = None) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, input=input_data, capture_output=True, timeout=timeout)
        return p.returncode, decode(p.stdout), decode(p.stderr)
    except subprocess.TimeoutExpired as e:
        return -998, decode(e.stdout or b"") if isinstance(e.stdout, bytes) else "", "LOCAL_TIMEOUT"


def ssh_py(host: str, mode: str, payload: dict, timeout: int = 120, retries: int = 4) -> dict:
    import base64
    b64 = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    remote_cmd = f"python3 -c \"import sys,base64; s=sys.stdin.read(); sys.argv=['x','{mode}',base64.b64decode('{b64}').decode()]; exec(s)\""
    last_err = ""
    for attempt in range(retries):
        rc, out, err = run_local(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", host, remote_cmd],
            timeout,
            input_data=REMOTE_PY.encode("utf-8"),
        )
        if rc == 0:
            lines = [l for l in out.splitlines() if l.strip().startswith("{")]
            if lines:
                return json.loads(lines[-1])
            last_err = f"no JSON output: {out[-400:]} {err[-400:]}"
        else:
            last_err = f"rc={rc} err={err[-400:]}"
        # Retry transient SSH/network/timeout failures (non-zero rc, -998 timeout, empty output)
        time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"ssh_py({mode}) failed after {retries} attempts: {last_err}")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(4 * 1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def ensure_remote_ipa(host: str, ipa: Path, log) -> str:
    size = ipa.stat().st_size
    digest = sha256_of(ipa)[:16]
    base_dir = "Desktop/XCodeCross/shared_ipa"
    # Resolve $HOME once via simple ssh
    rc, home, _ = run_local(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, 'printf %s "$HOME"'], 30)
    if rc != 0 or not home.strip():
        raise RuntimeError("cannot resolve remote HOME")
    home = home.strip()
    remote_dir = f"{home}/{base_dir}"
    run_local(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, f"mkdir -p '{remote_dir}'"], 30)
    remote_dst = f"{remote_dir}/{digest}.ipa"
    lock_dir = f"/tmp/xcross_ipa_upload_{digest}.lock"
    st = ssh_py(host, "check_cache", {"remote_ipa": remote_dst, "size": size}, 30)
    if st.get("ok"):
        log(f"[upload] cache hit: {remote_dst}")
        return remote_dst

    locked = ssh_py(host, "try_lock", {"lock_dir": lock_dir}, 30).get("locked", False)
    if not locked:
        log("[upload] another process is uploading this IPA hash; waiting on shared cache...")
        t0 = time.time()
        while time.time() - t0 < 1200:
            time.sleep(10)
            st = ssh_py(host, "check_cache", {"remote_ipa": remote_dst, "size": size}, 30)
            if st.get("ok"):
                log("[upload] shared cache ready (uploaded by peer)")
                return remote_dst
            if int(time.time() - t0) % 120 < 15:
                ssh_py(host, "clean_stale_lock", {"lock_dir": lock_dir}, 30)
        raise RuntimeError("timed out waiting for peer IPA upload")

    part = f"{remote_dst}.part.{os.getpid()}"
    try:
        log(f"[upload] uploading {ipa} -> {remote_dst} ({size / 1048576:.1f} MB)...")
        rc, out, err = run_local(["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", str(ipa), f"{host}:{part}"], 1800)
        if rc != 0:
            raise RuntimeError(f"scp failed rc={rc}: {err[-400:]}")
        fin = ssh_py(host, "finalize_cache", {"part": part, "dst": remote_dst, "lock_dir": lock_dir}, 60)
        if not fin.get("ok"):
            raise RuntimeError(f"finalize_cache failed: {fin}")
        log("[upload] upload complete and published atomically")
        return remote_dst
    except Exception:
        ssh_py(host, "clean_stale_lock", {"lock_dir": lock_dir}, 30)
        raise


def image_stats(path: Path, prev_bytes: bytes | None):
    try:
        from PIL import Image, ImageChops, ImageStat
        import io
        im = Image.open(path).convert("L")
        st = ImageStat.Stat(im)
        mean_l = round(st.mean[0], 2)
        std_l = round(st.stddev[0], 2)
        diff = None
        cur_bytes = path.read_bytes()
        if prev_bytes is not None:
            try:
                prev_im = Image.open(io.BytesIO(prev_bytes)).convert("L").resize(im.size)
                diff_im = ImageChops.difference(im, prev_im)
                diff = round(ImageStat.Stat(diff_im).mean[0], 3)
            except Exception:
                diff = None
        return mean_l, std_l, diff, cur_bytes
    except Exception as e:
        return None, None, None, prev_bytes


def main() -> int:
    ap = argparse.ArgumentParser(description="Parallel-safe iOS Simulator smoke/soak runner")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--lane", choices=sorted(LANES.keys()))
    g.add_argument("--udid", help="Explicit simulator UDID (protected user UDID is refused)")
    src = ap.add_mutually_exclusive_group(required=False)
    src.add_argument("--ipa", type=Path, help="Local Windows IPA path (deduplicated shared upload)")
    src.add_argument("--remote-ipa", help="Already uploaded IPA path on Mac")
    ap.add_argument("--bundle-id", default=None, help="Expected bundle id (default: read from IPA Info.plist)")
    ap.add_argument("--run-id", default=None, help="Run identifier for remote isolation (default: lane_timestamp)")
    ap.add_argument("--duration-sec", type=int, default=60, help="Observation duration seconds (soak: 1800-7200)")
    ap.add_argument("--sample-interval", type=int, default=15)
    ap.add_argument("--screenshot-interval", type=int, default=60, help="0 disables periodic screenshots")
    ap.add_argument("--initial-wait-sec", type=int, default=15)
    ap.add_argument("--launch-arg", action="append", default=[])
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--host", default="macmini")
    ap.add_argument("--clean-install", action="store_true")
    ap.add_argument("--no-gui", action="store_true", help="Do not open Simulator.app window on Mac desktop")
    ap.add_argument("--no-install", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--leave-running", action="store_true", help="Do not terminate app at end of test")
    ap.add_argument("--allow-crash-reports", action="store_true", help="Do not fail on new .ips matching the app")
    ap.add_argument("--fail-on-black", action="store_true", help="Fail if all sampled screenshots have luma stddev < 3.0 (after initial wait)")
    ap.add_argument("--attach", action="store_true", help="Attach to already-installed app on this lane without IPA upload/install/relaunch (launches only if not running; requires --bundle-id)")
    ap.add_argument("--min-samples", type=int, default=1, help="Minimum samples to collect before duration_sec can finish the run")
    args = ap.parse_args()

    udid = LANES[args.lane] if args.lane else args.udid
    lane_name = args.lane or f"udid_{udid[:8]}"
    if udid.upper() in PROTECTED_UDIDS:
        print(f"[REFUSED] UDID {udid} is the protected user simulator. Use lane0..lane3 or another UDID.", file=sys.stderr)
        return 64

    run_id = args.run_id or f"{lane_name}_{time.strftime('%Y%m%d_%H%M%S')}"
    out_dir = args.out_dir or Path(r"D:\XCodeCross\.ultragamestudio\tests\parallel_sim") / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    def log(msg: str):
        print(f"[{time.strftime('%H:%M:%S')}] [{lane_name}] {msg}", flush=True)

    rc, home, _ = run_local(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", args.host, 'printf %s "$HOME"'], 30)
    if rc != 0 or not home.strip():
        print("[FAIL] cannot reach Mac via ssh", file=sys.stderr)
        return 2
    work_dir = f"{home.strip()}/Desktop/XCodeCross/lanes/{lane_name}/{run_id}"

    result = {
        "run_id": run_id, "lane": lane_name, "udid": udid, "work_dir": work_dir,
        "status": "FAIL", "reason": None, "exit_code": 1, "pid": None,
        "samples": 0, "crashes": [], "screenshots": [], "visual_review_required": True,
    }

    if args.ipa and not args.ipa.is_file():
        result.update(reason="local_ipa_missing", exit_code=2)
        json.dump(result, open(out_dir / "result.json", "w", encoding="utf-8"), indent=2)
        return 2

    try:
        if args.attach:
            if not args.bundle_id:
                result.update(reason="attach_requires_bundle_id", exit_code=2)
                json.dump(result, open(out_dir / "result.json", "w", encoding="utf-8"), indent=2)
                return 2
            log(f"attaching on {udid} work_dir={work_dir} bundle={args.bundle_id}")
            prep = ssh_py(args.host, "attach", {
                "udid": udid, "work_dir": work_dir, "bundle_id": args.bundle_id,
                "launch_args": args.launch_arg,
            }, timeout=180)
        else:
            if not args.ipa and not args.remote_ipa:
                result.update(reason="ipa_or_remote_ipa_required", exit_code=2)
                json.dump(result, open(out_dir / "result.json", "w", encoding="utf-8"), indent=2)
                return 2
            remote_ipa = args.remote_ipa if args.remote_ipa else ensure_remote_ipa(args.host, args.ipa, log)
            log(f"preparing on {udid} work_dir={work_dir}")
            prep = ssh_py(args.host, "prepare", {
                "udid": udid, "work_dir": work_dir, "remote_ipa": remote_ipa,
                "bundle_id": args.bundle_id, "clean_install": args.clean_install,
                "no_gui": args.no_gui, "launch_args": args.launch_arg,
            }, timeout=420)
        if not prep.get("ok"):
            result.update(reason=f"prepare_failed_{prep.get('stage')}", exit_code=3, detail=prep)
            log(f"prepare FAILED: {prep}")
            json.dump(result, open(out_dir / "result.json", "w", encoding="utf-8"), indent=2)
            return 3
        result["pid"] = prep["pid"]
        result["bundle_id"] = prep["bundle_id"]
        result["codesign_rc"] = prep["codesign_rc"]
        log(f"launched pid={prep['pid']} bundle={prep['bundle_id']} codesign_rc={prep['codesign_rc']}")

        # Write telemetry header (jsonl, one line per sample)
        tel_path = out_dir / "telemetry.jsonl"
        tel_f = open(tel_path, "a", encoding="utf-8")

        time.sleep(max(0, args.initial_wait_sec))
        start_obs = time.time()
        prev_png_bytes = None
        last_shot_el = 0.0
        idx = 0
        black_streak = 0
        status = "PASS"
        reason = "completed_duration"
        exit_code = 0

        while True:
            el = time.time() - start_obs + args.initial_wait_sec
            want_shot = args.screenshot_interval > 0 and (el - last_shot_el >= args.screenshot_interval or idx == 0)
            s = ssh_py(args.host, "sample", {"work_dir": work_dir, "udid": udid, "screenshot": want_shot}, timeout=90)
            idx += 1
            s["elapsed_wall_s"] = round(el, 2)
            mean_l = std_l = diff = None
            if want_shot and s.get("shot_remote"):
                last_shot_el = el
                local_png = out_dir / f"shot_{idx:04d}_{int(el)}s.png"
                rc_sc, _, _ = run_local(["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", f"{args.host}:{s['shot_remote']}", str(local_png)], 120)
                if rc_sc == 0 and local_png.is_file():
                    mean_l, std_l, diff, prev_png_bytes = image_stats(local_png, prev_png_bytes)
                    rel = str(local_png)
                    result["screenshots"].append(rel)
                    s["screenshot_local"] = rel
                    s["luma_mean"] = mean_l
                    s["luma_std"] = std_l
                    s["frame_diff_mean"] = diff
            tel_f.write(json.dumps(s, ensure_ascii=False) + "\n")
            tel_f.flush()
            result["samples"] = idx
            log(f"sample {idx}: alive={s['alive']} t={s['t']}s cpu={s['cpu_pct']}% rss={s['rss_mb']}MB stderr={s['stderr_size']}B luma_std={std_l} diff={diff} new_ips={s['new_ips_all']}")

            if s["app_crash_ips"] and not args.allow_crash_reports:
                status, reason, exit_code = "FAIL", "app_crash_ips", 11
                result["crashes"] = s["app_crash_ips"]
                result["crash_brief"] = s["crash_brief"]
                # Grab final screenshot for visual diagnosis
                try:
                    s_fin = ssh_py(args.host, "sample", {"work_dir": work_dir, "udid": udid, "screenshot": True}, timeout=90)
                    if s_fin.get("shot_remote"):
                        local_png = out_dir / "crash_last_shot.png"
                        run_local(["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", f"{args.host}:{s_fin['shot_remote']}", str(local_png)], 120)
                except Exception:
                    pass
                break
            if not s["alive"]:
                status, reason, exit_code = "FAIL", "process_exited", 10
                try:
                    s_fin = ssh_py(args.host, "sample", {"work_dir": work_dir, "udid": udid, "screenshot": True}, timeout=90)
                    if s_fin.get("shot_remote"):
                        local_png = out_dir / "exit_last_shot.png"
                        run_local(["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", f"{args.host}:{s_fin['shot_remote']}", str(local_png)], 120)
                except Exception:
                    pass
                break
            if args.fail_on_black and std_l is not None:
                if std_l < 3.0:
                    black_streak += 1
                    if black_streak >= 3:
                        status, reason, exit_code = "FAIL", "black_screen_frames", 12
                        break
                else:
                    black_streak = 0
            if s.get("mem_free_pct") is not None and s["mem_free_pct"] < 10:
                result.setdefault("warnings", []).append(f"low host memory free {s['mem_free_pct']}%")
            if time.time() - start_obs + args.initial_wait_sec >= args.duration_sec and idx >= max(1, args.min_samples):
                break
            time.sleep(max(3, args.sample_interval))

        tel_f.close()
        result["status"] = status
        result["reason"] = reason
        result["exit_code"] = exit_code
        result["duration_wall_s"] = round(time.time() - t0, 1)
        json.dump(result, open(out_dir / "result.json", "w", encoding="utf-8"), indent=2, ensure_ascii=False)
        log(f"RESULT {status} reason={reason} exit={exit_code} out_dir={out_dir}")

        if not args.leave_running and status == "FAIL":
            try:
                ssh_py(args.host, "terminate", {"udid": udid, "bundle_id": result.get("bundle_id") or ""}, timeout=45)
            except Exception:
                pass
        return exit_code
    except Exception as e:
        result["status"] = "FAIL"
        result["reason"] = f"runner_exception: {type(e).__name__}: {e}"[:500]
        result["exit_code"] = 2
        result["duration_wall_s"] = round(time.time() - t0, 1)
        json.dump(result, open(out_dir / "result.json", "w", encoding="utf-8"), indent=2, ensure_ascii=False)
        log(f"RUNNER EXCEPTION: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
