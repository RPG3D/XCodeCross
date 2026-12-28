"""Unified CLI for XCodeCross Device Bridge (Phase 1 - Python / pymobiledevice3)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from .bundle_runner import run_redeploy_bundle
from .doctor import check_usbmuxd_tcp, ensure_driver_ready, run_doctor
from .errors import CommandResult, ExitCode, XCrossDeviceError, emit_error, emit_json
from .ipa_inspect import inspect_ipa_or_app
from .lldb_bridge import run_debug_proxy, run_lldb_batch
from .session import (
    capture_screenshot,
    collect_syslog,
    crash_clear,
    crash_list,
    crash_pull,
    diagnostics_action,
    get_device_info,
    install_app,
    install_profile,
    kill_process,
    launch_app,
    list_apps,
    list_devices,
    list_processes,
    list_profiles,
    mount_ddi,
    prepare_device,
    remove_profile,
    sample_perf,
    sandbox_ls,
    sandbox_pull,
    sandbox_push,
    uninstall_app,
)
from .symbolizer import symbolicate_ips


def _parse_kv_pairs(pairs: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in pairs or []:
        if "=" in item:
            k, v = item.split("=", 1)
            out[k] = v
    return out


def _print_human(cmd: str, data: Any) -> None:
    if cmd == "doctor":
        print(f"Python: {data['python_version']} ({data['python']})")
        print(f"pymobiledevice3: {data['pymobiledevice3_version']} | Pillow: {data['pillow_available']}")
        print(f"usbmuxd (127.0.0.1:27015): {'OK' if data['usbmuxd_tcp_27015']['ok'] else 'FAIL'} - {data['usbmuxd_tcp_27015']['detail']}")
        print(
            f"Apple Services: {len(data['apple_services'])} | USB Apple Devices: {len(data['usb_apple_devices'])} "
            f"| USB Error Devices: {len(data.get('usb_problem_devices', []))}"
        )
        for k, v in data["tools"].items():
            print(f"  tool.{k}: {v or 'MISSING'}")
        if data["recommendations"]:
            print("Recommendations:")
            for r in data["recommendations"]:
                print(f"  - {r}")
        return
    if cmd == "setup-driver":
        print(f"Driver Setup: {'OK' if data.get('ok') else 'FAIL'} | action={data.get('action')} | method={data.get('method')}")
        if data.get("detail"):
            print(f"Detail: {data['detail']}")
        return
    if cmd == "devices":
        if not data:
            print("No iOS devices detected.")
            return
        for d in data:
            print(
                f"{d.get('udid')} | {d.get('name') or '?'} | {d.get('product_type') or '?'} | "
                f"iOS {d.get('product_version') or '?'} | {d.get('connection_type')} | devmode={d.get('developer_mode_enabled')}"
            )
        return
    if cmd == "crash" and isinstance(data, dict) and "text_summary" in data:
        print(data["text_summary"])
        return
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="xcross-deploy",
        description="XCodeCross Windows iOS USB Bridge & Debug CLI (Phase 1 - pymobiledevice3)",
    )
    p.add_argument("--udid", default=None, help="Target device UDID (auto-select if single device)")
    p.add_argument("--json", dest="as_json", action="store_true", help="Emit structured JSON output")
    p.add_argument(
        "--auto-setup",
        action="store_true",
        help="Automatically install/start Apple Mobile Device Support driver if usbmuxd is missing",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    p_doc = sub.add_parser("doctor", help="Check host Apple driver/AMDS, USB, LLVM, rcodesign, pymobiledevice3")
    p_doc.add_argument("--fix", action="store_true", help="Auto-install/start missing Apple USB driver & AMDS service")
    p_doc.add_argument("-y", "--yes", action="store_true", help="Skip interactive confirmation when fixing")
    p_doc.add_argument(
        "--source",
        choices=["auto", "amds", "msi-direct", "itunes", "apple-devices"],
        default="auto",
        help="Driver installer source (default: auto -> winget Apple.AppleMobileDeviceSupport + MSI fallback)",
    )

    p_drv = sub.add_parser("setup-driver", help="Detect and install/start Apple Mobile Device USB Driver & AMDS")
    p_drv.add_argument(
        "--source",
        choices=["auto", "amds", "msi-direct", "itunes", "apple-devices"],
        default="auto",
        help="Installer source (default: auto)",
    )
    p_drv.add_argument("-y", "--yes", action="store_true", help="Install without interactive confirmation")
    p_drv.add_argument("--check-only", action="store_true", help="Only detect what needs installation/start")
    sub.add_parser("devices", help="List USB/network iOS devices")
    sub.add_parser("info", help="Detailed device profile, DDI and battery state")

    p_prep = sub.add_parser("prepare", help="Pair, check Developer Mode, mount DDI and verify RSD")
    p_prep.add_argument("--no-dev-mode", action="store_true", help="Do not request the Developer Mode switch in Settings")
    p_prep.add_argument("--no-tunnel-test", action="store_true", help="Skip RSD tunnel connectivity test")

    p_ddi = sub.add_parser("mount-ddi", help="Mount Developer Disk Image (auto Personalized DDI on iOS 17+)")
    p_ddi.add_argument("--replace", action="store_true", help="Replace existing mounted DDI")

    p_v = sub.add_parser("verify-ipa", help="Static pre-flight check of .ipa/.app signing & provisioning")
    p_v.add_argument("ipa", type=Path, help="Path to .ipa or .app")
    p_v.add_argument("--target-udid", default=None, help="Check if this UDID is provisioned")

    p_prof = sub.add_parser("profile", help="Manage device provisioning profiles (misagent)")
    p_prof_sub = p_prof.add_subparsers(dest="profile_cmd", required=True)
    p_prof_sub.add_parser("list", help="List installed profiles")
    p_prof_i = p_prof_sub.add_parser("install", help="Install a .mobileprovision")
    p_prof_i.add_argument("path", type=Path)
    p_prof_r = p_prof_sub.add_parser("remove", help="Remove profile by UUID")
    p_prof_r.add_argument("uuid")

    p_apps = sub.add_parser("apps", help="List installed apps")
    p_apps.add_argument("--all", dest="all_apps", action="store_true", help="Include system apps")
    p_apps.add_argument("--filter", default=None, help="Filter by bundle ID or name")

    p_inst = sub.add_parser("install", help="Install/replace .ipa on device")
    p_inst.add_argument("ipa", type=Path)
    p_inst.add_argument("--no-verify", action="store_true", help="Skip static signing pre-flight check")
    clean_help = "Uninstall the target and delete its sandbox before installation, even with --no-verify"
    p_inst.add_argument("--clean", action="store_true", help=clean_help)

    p_un = sub.add_parser("uninstall", help="Uninstall app by bundle ID")
    p_un.add_argument("bundle_id")

    p_ps = sub.add_parser("ps", help="List running processes on device (DVT)")
    p_ps.add_argument("--filter", default=None)

    p_kill = sub.add_parser("kill", help="Kill running process by bundle ID or PID")
    p_kill.add_argument("target", help="Bundle ID or numeric PID")

    p_launch = sub.add_parser("launch", help="Launch installed app via DVT")
    p_launch.add_argument("bundle_id")
    p_launch.add_argument("--arg", action="append", default=[], help="Launch argument (repeatable)")
    p_launch.add_argument("--env", action="append", default=[], help="KEY=VALUE environment variable (repeatable)")
    p_launch.add_argument("--no-kill-existing", action="store_true")
    p_launch.add_argument("--wait-for-debugger", action="store_true")
    p_launch.add_argument("--disable-memory-limit", action="store_true")
    p_launch.add_argument("--console", action="store_true", help="Stream stdout/stderr from launched process")
    p_launch.add_argument("--duration", type=float, default=0.0, help="Stop console capture after N seconds")
    p_launch.add_argument("--console-out", type=Path, default=None)
    p_launch.add_argument("--rsd", action="store_true", help="(Compat flag) RSD is auto-enabled on iOS 17+")

    p_log = sub.add_parser("syslog", help="Capture structured device logs (os_trace_relay)")
    p_log.add_argument("--process", default=None, help="Process name substring")
    p_log.add_argument("--match", default=None, help="Message/subsystem regex filter")
    p_log.add_argument("--exclude", default=None, help="Exclude regex")
    p_log.add_argument("--duration", type=float, default=10.0, help="Seconds to capture (0=until Ctrl+C)")
    p_log.add_argument("--until-pattern", default=None, help="Stop early when message matches regex")
    p_log.add_argument("--max-lines", type=int, default=5000)
    p_log.add_argument("--out", type=Path, default=None, help="Output file path")
    p_log.add_argument("--text", action="store_true", help="Write plain text instead of JSONL")

    p_shot = sub.add_parser("screenshot", help="Capture device screen PNG (DVT / screenshotr)")
    p_shot.add_argument("--out", required=True, type=Path)
    p_shot.add_argument("--max-dim", type=int, default=0, help="Also save resized AI thumbnail with max edge")
    p_shot.add_argument("--thumb-out", type=Path, default=None)

    p_sb = sub.add_parser("sandbox", help="Inspect/pull/push app sandbox via house_arrest")
    p_sb_sub = p_sb.add_subparsers(dest="sandbox_cmd", required=True)
    p_sb_ls = p_sb_sub.add_parser("ls")
    p_sb_ls.add_argument("bundle_id")
    p_sb_ls.add_argument("remote_path", nargs="?", default="/")
    p_sb_ls.add_argument("--documents", action="store_true")
    p_sb_pull = p_sb_sub.add_parser("pull")
    p_sb_pull.add_argument("bundle_id")
    p_sb_pull.add_argument("remote_path")
    p_sb_pull.add_argument("local_dir", type=Path)
    p_sb_pull.add_argument("--documents", action="store_true")
    p_sb_push = p_sb_sub.add_parser("push")
    p_sb_push.add_argument("bundle_id")
    p_sb_push.add_argument("local_path", type=Path)
    p_sb_push.add_argument("remote_path")
    p_sb_push.add_argument("--documents", action="store_true")

    p_cr = sub.add_parser("crash", help="List, pull, clear, and symbolicate .ips crash reports")
    p_cr_sub = p_cr.add_subparsers(dest="crash_cmd", required=True)
    p_cr_ls = p_cr_sub.add_parser("list")
    p_cr_ls.add_argument("--filter", default=None)
    p_cr_pull = p_cr_sub.add_parser("pull")
    p_cr_pull.add_argument("--out", required=True, type=Path)
    p_cr_pull.add_argument("--match", default=None)
    p_cr_pull.add_argument("--entry", default="/")
    p_cr_pull.add_argument("--erase", action="store_true")
    p_cr_clr = p_cr_sub.add_parser("clear")
    p_cr_clr.add_argument("--match", default=None)
    p_cr_sym = p_cr_sub.add_parser("symbolicate")
    p_cr_sym.add_argument("ips", type=Path, help="Path to .ips crash report")
    p_cr_sym.add_argument("--symbols", action="append", default=[], type=Path, help="Unstripped Mach-O / dSYM / dir (repeatable)")
    p_cr_sym.add_argument("--all-threads", action="store_true")
    p_cr_sym.add_argument("--out", type=Path, default=None)

    p_perf = sub.add_parser("perf", help="Sample CPU & physical memory footprint via DVT sysmontap")
    p_perf.add_argument("--process", default=None)
    p_perf.add_argument("--pid", type=int, default=None)
    p_perf.add_argument("--duration", type=float, default=5.0)
    p_perf.add_argument("--interval-ms", type=int, default=1000)

    p_diag = sub.add_parser("diagnostics", help="Battery, device diagnostics, and restart")
    p_diag.add_argument("action", choices=["info", "battery", "restart"])

    p_dbg = sub.add_parser("debug-proxy", help="Forward device debugserver over USB/RSD to local TCP port")
    p_dbg.add_argument("--port", type=int, default=0, help="Local TCP port (0=auto)")
    p_dbg.add_argument("--host", default="127.0.0.1")
    p_dbg.add_argument("--bundle-id", default=None)
    p_dbg.add_argument("--binary", type=Path, default=None)

    p_lldb = sub.add_parser("lldb-batch", help="Attach/launch via native Windows lldb.exe and dump crash/breakpoint state")
    p_lldb.add_argument("bundle_id")
    p_lldb.add_argument("--binary", type=Path, default=None)
    p_lldb.add_argument("--break", dest="breakpoints", action="append", default=[])
    p_lldb.add_argument("--command", dest="commands", action="append", default=[])
    p_lldb.add_argument("--timeout", type=float, default=300.0)
    p_lldb.add_argument("--out", type=Path, default=None)

    p_red = sub.add_parser("redeploy", help="One-shot AI loop: install -> launch -> syslog/perf/screenshot/sandbox/crash bundle")
    p_red.add_argument("--ipa", type=Path, default=None)
    p_red.add_argument("--bundle-id", default=None)
    p_red.add_argument("--out-dir", type=Path, default=None)
    p_red.add_argument("--symbols", action="append", default=[], type=Path)
    p_red.add_argument("--duration", type=float, default=8.0)
    p_red.add_argument("--screenshot-delay", type=float, default=3.0)
    p_red.add_argument("--max-dim", type=int, default=1280)
    p_red.add_argument("--clean", action="store_true", help=clean_help)
    p_red.add_argument("--skip-install", action="store_true")
    p_red.add_argument("--no-verify", action="store_true")
    p_red.add_argument("--sandbox-path", default="/Documents")
    p_red.add_argument("--no-perf", action="store_true")
    p_red.add_argument("--arg", action="append", default=[])
    p_red.add_argument("--env", action="append", default=[])

    return p


async def _dispatch(args: argparse.Namespace) -> CommandResult:
    cmd = args.cmd
    udid = args.udid

    if cmd == "doctor":
        if args.fix:
            setup_res = ensure_driver_ready(
                source=args.source,
                yes=bool(args.yes or args.auto_setup),
                prompt_if_interactive=not args.as_json,
            )
            data = setup_res["doctor"]
            data["fix_result"] = {k: v for k, v in setup_res.items() if k != "doctor"}
        else:
            data = run_doctor()
        code = ExitCode.OK if data["ready_for_usb"] else ExitCode.DRIVER_AMDS_ERROR
        return CommandResult(ok=data["ready_for_usb"], command=cmd, data=data, exit_code=code)

    if cmd == "setup-driver":
        data = ensure_driver_ready(
            source=args.source,
            yes=bool(args.yes or args.auto_setup),
            prompt_if_interactive=not args.as_json,
            check_only=args.check_only,
        )
        code = ExitCode.OK if data.get("ok") else ExitCode.DRIVER_AMDS_ERROR
        return CommandResult(ok=bool(data.get("ok")), command=cmd, data=data, exit_code=code)

    # Auto-detect missing Apple USB driver / AMDS before any device-touching command
    needs_device = cmd not in ("verify-ipa",) and not (cmd == "crash" and getattr(args, "crash_cmd", None) == "symbolicate")
    if needs_device and os.name == "nt":
        ok_tcp, _ = check_usbmuxd_tcp()
        if not ok_tcp:
            env_auto = os.environ.get("XCROSS_AUTO_SETUP_DRIVER", "").strip().lower() in ("1", "true", "yes")
            if args.auto_setup or env_auto:
                setup_res = ensure_driver_ready(source="auto", yes=True, prompt_if_interactive=False)
                if not setup_res.get("ok"):
                    raise XCrossDeviceError(
                        f"自动安装/启动 Apple Mobile Device Support 失败: {setup_res.get('detail')}",
                        code=ExitCode.DRIVER_AMDS_ERROR,
                        hint="请运行 setup-driver --yes 检查安装日志，或确认已放行 UAC 权限弹窗。",
                    )
            elif not args.as_json and sys.stdin.isatty():
                setup_res = ensure_driver_ready(source="auto", yes=False, prompt_if_interactive=True)
                if not setup_res.get("ok"):
                    raise XCrossDeviceError(
                        f"Apple USB 驱动 / AMDS 未就绪: {setup_res.get('detail')}",
                        code=ExitCode.DRIVER_AMDS_ERROR,
                        hint="请运行 setup-driver --yes 或追加 --auto-setup 自动安装驱动。",
                    )

    if cmd == "devices":
        data = await list_devices()
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "info":
        data = await get_device_info(udid=udid)
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "prepare":
        data = await prepare_device(
            udid=udid,
            enable_dev_mode=not args.no_dev_mode,
            test_tunnel=not args.no_tunnel_test,
        )
        return CommandResult(
            ok=data["ready"],
            command=cmd,
            data=data,
            exit_code=ExitCode.OK if data["ready"] else (
                ExitCode.PAIR_OR_DEVMODE_ERROR if data.get("developer_mode_enabled") is False else ExitCode.DDI_OR_TUNNEL_ERROR
            ),
        )

    if cmd == "mount-ddi":
        data = await mount_ddi(udid=udid, replace=args.replace)
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "verify-ipa":
        data = inspect_ipa_or_app(args.ipa, target_udid=args.target_udid or udid)
        return CommandResult(
            ok=data["installable"],
            command=cmd,
            data=data,
            exit_code=ExitCode.OK if data["installable"] else ExitCode.SIGNING_ERROR,
        )

    if cmd == "profile":
        if args.profile_cmd == "list":
            return CommandResult(ok=True, command=cmd, data=await list_profiles(udid=udid))
        if args.profile_cmd == "install":
            return CommandResult(ok=True, command=cmd, data=await install_profile(args.path, udid=udid))
        if args.profile_cmd == "remove":
            return CommandResult(ok=True, command=cmd, data=await remove_profile(args.uuid, udid=udid))

    if cmd == "apps":
        data = await list_apps(udid=udid, user_only=not args.all_apps, filter_text=args.filter)
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "install":
        data = await install_app(args.ipa, udid=udid, verify=not args.no_verify, clean=args.clean)
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "uninstall":
        return CommandResult(ok=True, command=cmd, data=await uninstall_app(args.bundle_id, udid=udid))

    if cmd == "ps":
        return CommandResult(ok=True, command=cmd, data=await list_processes(udid=udid, filter_text=args.filter))

    if cmd == "kill":
        return CommandResult(ok=True, command=cmd, data=await kill_process(args.target, udid=udid))

    if cmd == "launch":
        data = await launch_app(
            bundle_id=args.bundle_id,
            udid=udid,
            arguments=args.arg,
            env=_parse_kv_pairs(args.env),
            kill_existing=not args.no_kill_existing,
            wait_for_debugger=args.wait_for_debugger,
            disable_memory_limit=args.disable_memory_limit,
            console=args.console,
            duration=args.duration,
            console_out=args.console_out,
        )
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "syslog":
        data = await collect_syslog(
            udid=udid,
            process=args.process,
            match=args.match,
            exclude=args.exclude,
            duration=args.duration,
            until_pattern=args.until_pattern,
            max_lines=args.max_lines,
            out_path=args.out,
            as_jsonl=not args.text,
            echo=not args.as_json and args.out is None,
        )
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "screenshot":
        data = await capture_screenshot(
            out_path=args.out,
            udid=udid,
            max_dim=args.max_dim,
            thumb_path=args.thumb_out,
        )
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "sandbox":
        if args.sandbox_cmd == "ls":
            data = await sandbox_ls(args.bundle_id, args.remote_path, udid=udid, documents_only=args.documents)
        elif args.sandbox_cmd == "pull":
            data = await sandbox_pull(args.bundle_id, args.remote_path, args.local_dir, udid=udid, documents_only=args.documents)
        else:
            data = await sandbox_push(args.bundle_id, args.local_path, args.remote_path, udid=udid, documents_only=args.documents)
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "crash":
        if args.crash_cmd == "list":
            data = await crash_list(udid=udid, filter_text=args.filter)
        elif args.crash_cmd == "pull":
            data = await crash_pull(args.out, udid=udid, match=args.match, erase=args.erase, entry=args.entry)
        elif args.crash_cmd == "clear":
            data = await crash_clear(udid=udid, match=args.match)
        else:
            data = symbolicate_ips(args.ips, symbol_paths=args.symbols, all_threads=args.all_threads)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(data["text_summary"], encoding="utf-8")
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "perf":
        data = await sample_perf(
            udid=udid,
            process=args.process,
            pid=args.pid,
            duration=args.duration,
            interval_ms=args.interval_ms,
        )
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "diagnostics":
        data = await diagnostics_action(args.action, udid=udid)
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "debug-proxy":
        data = await run_debug_proxy(
            udid=udid,
            local_port=args.port,
            host=args.host,
            bundle_id=args.bundle_id,
            local_binary=args.binary,
            as_json=args.as_json,
        )
        return CommandResult(ok=True, command=cmd, data=data)

    if cmd == "lldb-batch":
        data = await run_lldb_batch(
            bundle_id=args.bundle_id,
            udid=udid,
            local_binary=args.binary,
            breakpoints=args.breakpoints,
            extra_commands=args.commands,
            timeout_sec=args.timeout,
            out_path=args.out,
        )
        return CommandResult(ok=data["returncode"] == 0, command=cmd, data=data, exit_code=data["returncode"])

    if cmd == "redeploy":
        data = await run_redeploy_bundle(
            ipa_path=args.ipa,
            bundle_id=args.bundle_id,
            udid=udid,
            out_dir=args.out_dir,
            symbol_paths=args.symbols,
            duration=args.duration,
            screenshot_delay=args.screenshot_delay,
            max_dim=args.max_dim,
            clean=args.clean,
            skip_install=args.skip_install,
            verify=not args.no_verify,
            pull_sandbox_path=args.sandbox_path or None,
            collect_perf=not args.no_perf,
            arguments=args.arg,
            env=_parse_kv_pairs(args.env),
        )
        return CommandResult(
            ok=data["exit_code"] == ExitCode.OK,
            command=cmd,
            data=data,
            exit_code=data["exit_code"],
        )

    raise XCrossDeviceError(f"Unknown command: {cmd}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        res = asyncio.run(_dispatch(args))
    except XCrossDeviceError as err:
        return emit_error(err, as_json=args.as_json)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        err = XCrossDeviceError(f"{type(exc).__name__}: {exc}", code=ExitCode.GENERAL_ERROR)
        return emit_error(err, as_json=args.as_json)

    if args.as_json:
        emit_json(res.to_dict())
    else:
        _print_human(res.command, res.data)
    return res.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
