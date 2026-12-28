"""Windows LLDB commands shared by the USB bridge and offline source checks."""

from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .doctor import find_llvm_tool
from .errors import XCrossDeviceError


@dataclass
class DebugTarget:
    binary: Path | None = None
    dwarf: Path | None = None
    device_support: Path | None = None
    frameworks: Path | None = None
    source_map: dict[str, Path] = field(default_factory=dict)
    lldb: Path | None = None
    python_home: Path | None = None
    python_path: Path | None = None

    def runtime(self) -> tuple[Path, dict[str, str]]:
        exe = self.lldb or find_llvm_tool("lldb.exe")
        if not exe or not exe.is_file():
            raise FileNotFoundError("找不到 lldb.exe，请配置 lldb 或 XCROSS_LLVM_BIN。")
        env = os.environ.copy()
        home = self.python_home
        bindings = self.python_path
        if os.name == "nt":
            # LLDB embeds its own Python ABI, independent of the deployment venv.
            dlls = list(exe.parent.glob("python3[0-9]*.dll"))
            if not home and len(dlls) == 1 and os.environ.get("LOCALAPPDATA"):
                candidate = Path(os.environ["LOCALAPPDATA"]) / "Programs/Python" / dlls[0].stem
                if (candidate / "Lib/encodings").is_dir():
                    home = candidate
            if not bindings:
                candidate = exe.parent.parent / "lib/site-packages"
                if (candidate / "lldb").is_dir():
                    bindings = candidate
        for key, path in (("PYTHONHOME", home), ("PYTHONPATH", bindings)):
            if path:
                if not path.is_dir():
                    raise FileNotFoundError(f"LLDB {key} 目录不存在: {path}")
                env[key] = str(path)
        return exe, env

    def setup(self, remote_executable: str | None = None) -> list[str]:
        platform = "platform select remote-ios"
        if self.device_support:
            if not self.device_support.is_dir():
                raise FileNotFoundError(f"DeviceSupport 目录不存在: {self.device_support}")
            platform = f"platform select --sysroot {_quote(self.device_support)} remote-ios"
        commands = [
            platform,
            "settings set target.preload-symbols false",
            "settings set target.memory-module-load-level partial",
            # Avoid implicit Objective-C argument evaluation for each frame on Windows.
            r'settings set frame-format "frame #${frame.index}: ${frame.pc} {${module.file.basename} }${function.name}{ at ${line.file.basename}:${line.number}}\n"',
        ]
        if self.binary:
            symbols = f"--symfile {_quote(self.dwarf)} " if self.dwarf else ""
            commands.append(f"target create {symbols}{_quote(self.binary)}")
            if self.source_map:
                pairs = " ".join(f"{_quote(k)} {_quote(v)}" for k, v in self.source_map.items())
                commands.append(f"settings set target.source-map {pairs}")
            if remote_executable:
                if self.frameworks:
                    source = remote_executable.rsplit("/", 1)[0] + "/Frameworks"
                    commands.append(f"target modules search-paths add {_quote(source)} {_quote(self.frameworks)}")
                commands.append(
                    f"script lldb.target.module[0].SetPlatformFileSpec(lldb.SBFileSpec({_quote(remote_executable)}))"
                )
        return commands


def _quote(value: str | Path) -> str:
    text = value.as_posix() if isinstance(value, Path) else value
    if not text or any(c in text for c in "\r\n\x00" + chr(96)):
        raise ValueError("LLDB 参数包含空值、控制字符或反引号")
    return json.dumps(text, ensure_ascii=False)


def breakpoint_command(value: str) -> str:
    """Only a final :<decimal> designates a line. Preserve C++ :: and drive letters."""
    file, colon, line = value.rpartition(":")
    if colon and line.isdecimal() and not file.endswith(":"):
        if not file or int(line) < 1:
            raise ValueError("断点需要文件名和大于零的行号")
        return f"breakpoint set --file {_quote(file.replace(chr(92), '/'))} --line {int(line)}"
    if re.fullmatch(r"0x[0-9a-fA-F]+", value):
        return f"breakpoint set --address {value}"
    return f"breakpoint set --name {_quote(value)}"


def connect_commands(port: int, host: str = "127.0.0.1") -> list[str]:
    if not re.fullmatch(r"[A-Za-z0-9_.:-]+", host) or not 1 <= port <= 65535:
        raise ValueError("无效的本地调试代理地址")
    return [
        "script lldb.debugger.SetAsync(True)",
        f"process connect --plugin gdb-remote connect://{host}:{port}",
    ]


def _report(expression: str) -> str:
    return f'script import json; print("XCROSS_RESULT "+json.dumps({expression}),flush=True)'


def offline_commands(target: DebugTarget, breakpoint: str) -> list[str]:
    return [
        *target.setup(),
        breakpoint_command(breakpoint),
        "script bp=lldb.target.GetBreakpointAtIndex(0); addr=bp.GetLocationAtIndex(0).GetAddress()",
        _report(
            'dict(locations=bp.GetNumLocations(), uuid=addr.GetModule().GetUUIDString(), '
            'function=addr.GetFunction().GetName() or addr.GetSymbol().GetName(), '
            'file=addr.GetLineEntry().GetFileSpec().GetFilename(), '
            'source=str(addr.GetLineEntry()), line=addr.GetLineEntry().GetLine())'
        ),
        "quit",
    ]


def check_commands(target: DebugTarget, port: int) -> list[str]:
    return [
        *target.setup(),
        *connect_commands(port),
        _report('dict(connected=lldb.target.GetProcess().GetState()==lldb.eStateConnected)'),
        "quit",
    ]


def attach_commands(
    target: DebugTarget, port: int, remote_executable: str, pid: int,
    breakpoints: list[str], *, batch: bool, extra: list[str] | None = None,
) -> list[str]:
    cmds = [
        *target.setup(remote_executable),
        *connect_commands(port),
        "script lldb.debugger.SetAsync(False)",
        f"process attach --pid {pid}",
        *[breakpoint_command(bp) for bp in breakpoints],
    ]
    if breakpoints:
        cmds.append("process continue")
    if batch:
        cmds += [
            "thread backtrace -c 8",
            "script p=lldb.target.GetProcess(); t=p.GetSelectedThread(); f=t.GetFrameAtIndex(0)",
            _report(
                'dict(pid=p.GetProcessID(), breakpoint=t.GetStopReason()==lldb.eStopReasonBreakpoint, '
                'breakpoint_id=t.GetStopReasonDataAtIndex(0), uuid=f.GetModule().GetUUIDString(), '
                'file=f.GetLineEntry().GetFileSpec().GetFilename(), '
                'function=f.GetFunctionName(), source=str(f.GetLineEntry()), line=f.GetLineEntry().GetLine())'
            ),
            *(extra or []),
            "process detach",
            "quit",
        ]
    return cmds


def verify_stop(report: dict[str, Any], uuid: str, breakpoint: str, function: str | None, pid: int | None) -> None:
    if pid is None and not report.get("locations"):
        raise XCrossDeviceError("没有解析到本地断点，请检查符号和源文件。")
    if report.get("uuid") != uuid:
        raise XCrossDeviceError("LLDB 停止位置的模块 UUID 与本地主程序不匹配，请检查安装包及 dSYM。")
    if pid is not None and (
        report.get("pid") != pid or not report.get("breakpoint") or report.get("breakpoint_id") != 1
    ):
        raise XCrossDeviceError("目标进程未命中指定断点。初次 attach 的 SIGSTOP 不算成功。", details=report)
    line = re.search(r"(?<!:):(\d+)$", breakpoint)
    if line and report.get("line") != int(line[1]):
        raise XCrossDeviceError("断点行号不匹配，请检查源码版本和优化级别。", details=report)
    if line:
        requested = breakpoint[:line.start()].replace("\\", "/").rsplit("/", 1)[-1]
        if requested.casefold() != (report.get("file") or "").casefold():
            raise XCrossDeviceError("断点源文件名不匹配，请检查源码映射。", details=report)
    if function and function not in (report.get("function") or ""):
        raise XCrossDeviceError("断点函数与 expect_function 不匹配。", details=report)


def failure_details(result: dict[str, Any]) -> dict[str, Any]:
    # LLDB output can include source lines and application logs.
    return {key: result[key] for key in ("returncode", "dump_path") if key in result}


async def execute_lldb(
    target: DebugTarget,
    commands: list[str],
    *,
    interactive: bool = False,
    timeout: float = 300,
    out: Path | None = None,
    echo: bool = False,
) -> dict[str, Any]:
    exe, env = target.runtime()
    args = [str(exe), "--no-lldbinit"]
    if not interactive:
        args += ["--batch", "-o", "settings set auto-confirm true"]
    for cmd in commands:
        args.extend(("-o", cmd))
    if interactive:
        proc = await asyncio.create_subprocess_exec(*args, env=env)
        try:
            return {"returncode": await proc.wait(), "lldb_exe": str(exe)}
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
    report = {}
    tail = ""
    last = "LLDB startup"
    log = out.open("x", encoding="utf-8") if out else None
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, env=env, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, limit=1024 * 1024,
        )
        if proc.stdout is None:
            raise RuntimeError("LLDB output pipe unavailable")
        async with asyncio.timeout(timeout):
            async for row in proc.stdout:
                line = row.decode("utf-8", "replace").rstrip("\r\n")
                tail = (tail + line + "\n")[-6000:]
                if line.startswith("(lldb) "):
                    last = line
                if line.startswith("XCROSS_RESULT "):
                    report = json.loads(line.removeprefix("XCROSS_RESULT "))
                if log:
                    print(line, file=log, flush=True)
                if echo:
                    print(line, flush=True)
            rc = await proc.wait()
    except asyncio.TimeoutError as exc:
        raise XCrossDeviceError(
            f"LLDB 超时，最后命令为 {last}",
            hint="附加慢时检查对应 iOS 构建的 DeviceSupport。已继续运行时请确认 App 在前台且断点会执行。",
        ) from exc
    finally:
        if log:
            log.close()
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
    return {
        "returncode": rc, "lldb_exe": str(exe), "dump_path": str(out) if out else None,
        "stdout_tail": tail, "stderr_tail": "", "report": report,
    }
