"""USB debugserver TCP proxy + native Windows LLDB batch & lldb-dap bridge."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import subprocess
from pathlib import Path
from typing import Any

from packaging.version import Version

from .doctor import find_llvm_tool
from .errors import ExitCode, XCrossDeviceError
from .session import developer_provider_context, list_apps

DEBUGPROXY_RSD_SERVICE = "com.apple.internal.dt.remote.debugproxy"
DEBUGSERVER_LEGACY_SERVICE = "com.apple.debugserver.DVTSecureSocketProxy"


def pick_free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def build_lldb_connect_commands(
    port: int,
    host: str = "127.0.0.1",
    local_binary: Path | None = None,
    remote_app_path: str | None = None,
    pid: int | None = None,
    breakpoints: list[str] | None = None,
    launch: bool = False,
) -> list[str]:
    cmds = ["platform select remote-ios"]
    if local_binary:
        cmds.append(f'target create "{local_binary.as_posix()}"')
        if remote_app_path:
            cmds.append(
                f'script lldb.target.module[0].SetPlatformFileSpec(lldb.SBFileSpec("{remote_app_path}"))'
            )
    cmds.append(f"process connect connect://{host}:{port}")
    for bp in breakpoints or []:
        if ":" in bp and not bp.startswith("0x"):
            fname, line = bp.rsplit(":", 1)
            cmds.append(f"breakpoint set --file {fname} --line {line}")
        else:
            cmds.append(f"breakpoint set --name {bp}")
    if pid is not None:
        cmds.append(f"process attach --pid {pid}")
    elif launch:
        cmds.append("process launch")
    return cmds


async def run_debug_proxy(
    udid: str | None = None,
    local_port: int = 0,
    host: str = "127.0.0.1",
    bundle_id: str | None = None,
    local_binary: Path | None = None,
    as_json: bool = False,
) -> dict[str, Any]:
    from pymobiledevice3.tcp_forwarder import LockdownTcpForwarder

    port = local_port or pick_free_port(host)
    remote_app_path: str | None = None
    if bundle_id:
        with contextlib.suppress(Exception):
            apps = await list_apps(udid=udid, user_only=False, filter_text=bundle_id)
            for a in apps:
                if a["bundle_id"] == bundle_id:
                    remote_app_path = a.get("path")
                    break

    async with developer_provider_context(udid=udid) as (prov, meta):
        ios_ver = Version(meta.get("product_version") or "17.0")
        svc_name = DEBUGPROXY_RSD_SERVICE if ios_ver >= Version("17.0") else DEBUGSERVER_LEGACY_SERVICE
        lldb_path = find_llvm_tool("lldb.exe")
        lldb_dap_path = find_llvm_tool("lldb-dap.exe")
        connect_cmds = build_lldb_connect_commands(
            port=port,
            host=host,
            local_binary=local_binary,
            remote_app_path=remote_app_path,
            launch=bool(remote_app_path),
        )
        info = {
            "udid": meta["udid"],
            "transport": meta["transport"],
            "service": svc_name,
            "listen": f"{host}:{port}",
            "lldb_exe": str(lldb_path) if lldb_path else None,
            "lldb_dap_exe": str(lldb_dap_path) if lldb_dap_path else None,
            "remote_app_path": remote_app_path,
            "lldb_commands": connect_cmds,
            "status": "listening",
        }
        if as_json:
            print(json.dumps(info, ensure_ascii=False), flush=True)
        else:
            print(f"[debug-proxy] Listening on {host}:{port} -> {svc_name} ({meta['udid']})", flush=True)
            print("[debug-proxy] Run in LLDB:", flush=True)
            for c in connect_cmds:
                print(f"  (lldb) {c}", flush=True)
            print("[debug-proxy] Press Ctrl+C to stop.", flush=True)

        listening_event = asyncio.Event()
        forwarder = LockdownTcpForwarder(prov, port, svc_name, listening_event=listening_event)
        with contextlib.suppress(KeyboardInterrupt, asyncio.CancelledError):
            await forwarder.start(address=host)
        return info


async def run_lldb_batch(
    bundle_id: str,
    udid: str | None = None,
    local_binary: Path | None = None,
    breakpoints: list[str] | None = None,
    extra_commands: list[str] | None = None,
    timeout_sec: float = 30.0,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """
    Start a temporary debug-proxy, launch/attach via native Windows lldb.exe in batch mode,
    capture bt all / register read / frame variable / image list on stop or crash, and return dump.
    """
    from pymobiledevice3.tcp_forwarder import LockdownTcpForwarder

    lldb_exe = find_llvm_tool("lldb.exe")
    if not lldb_exe or not lldb_exe.exists():
        raise XCrossDeviceError(
            "未找到本地 lldb.exe (toolchain/llvm/bin/lldb.exe)",
            code=ExitCode.GENERAL_ERROR,
        )

    remote_app_path: str | None = None
    apps = await list_apps(udid=udid, user_only=False, filter_text=bundle_id)
    for a in apps:
        if a["bundle_id"] == bundle_id:
            remote_app_path = a.get("path")
            break
    if not remote_app_path:
        raise XCrossDeviceError(
            f"设备上未找到已安装应用 {bundle_id}，无法定位远程容器路径",
            code=ExitCode.GENERAL_ERROR,
        )

    port = pick_free_port("127.0.0.1")
    async with developer_provider_context(udid=udid) as (prov, meta):
        ios_ver = Version(meta.get("product_version") or "17.0")
        svc_name = DEBUGPROXY_RSD_SERVICE if ios_ver >= Version("17.0") else DEBUGSERVER_LEGACY_SERVICE
        listening_event = asyncio.Event()
        forwarder = LockdownTcpForwarder(prov, port, svc_name, listening_event=listening_event)
        proxy_task = asyncio.create_task(forwarder.start(address="127.0.0.1"))
        try:
            await asyncio.wait_for(listening_event.wait(), timeout=10.0)
            cmds = build_lldb_connect_commands(
                port=port,
                host="127.0.0.1",
                local_binary=local_binary,
                remote_app_path=remote_app_path,
                breakpoints=breakpoints,
                launch=True,
            )
            # After launch stops (breakpoint / signal / crash), dump diagnostic state
            cmds.extend(
                [
                    "thread list",
                    "bt all",
                    "register read",
                    "frame variable",
                    "image list",
                ]
            )
            if extra_commands:
                cmds.extend(extra_commands)
            cmds.append("process kill")
            cmds.append("quit")

            cli_args = [str(lldb_exe), "--batch", "--no-lldbinit"]
            for c in cmds:
                cli_args.extend(["-o", c])

            def _exec_lldb() -> tuple[int, str, str]:
                try:
                    proc = subprocess.run(
                        cli_args,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=timeout_sec,
                    )
                    return proc.returncode, proc.stdout, proc.stderr
                except subprocess.TimeoutExpired as te:
                    out = (te.stdout or b"").decode("utf-8", errors="replace") if isinstance(te.stdout, bytes) else (te.stdout or "")
                    err = (te.stderr or b"").decode("utf-8", errors="replace") if isinstance(te.stderr, bytes) else (te.stderr or "")
                    return 124, out, err + "\n[TIMEOUT]"

            rc, stdout, stderr = await asyncio.to_thread(_exec_lldb)
            combined = f"=== STDOUT ===\n{stdout}\n=== STDERR ===\n{stderr}\n"
            if out_path:
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(combined, encoding="utf-8")

            return {
                "udid": meta["udid"],
                "bundle_id": bundle_id,
                "remote_app_path": remote_app_path,
                "lldb_exe": str(lldb_exe),
                "returncode": rc,
                "dump_path": str(out_path) if out_path else None,
                "stdout_tail": stdout[-4000:],
                "stderr_tail": stderr[-1500:],
            }
        finally:
            proxy_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await proxy_task
