"""Explicit Windows build steps. A prebuilt project does not import UBT or require an SDK."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .debug_package import validate_symbols
from .doctor import find_llvm_tool, repo_root
from .errors import XCrossDeviceError


def _find_dsymutil() -> Path:
    path = find_llvm_tool("dsymutil.exe")
    if path:
        return path
    # Some LLVM Windows distributions omit dsymutil. A local NDK also ships a host build.
    ndks: list[Path] = []
    for var in ("ANDROID_NDK_HOME", "ANDROID_NDK_ROOT"):
        if os.environ.get(var):
            ndks.append(Path(os.environ[var]))
    android = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if not android and os.environ.get("LOCALAPPDATA"):
        android = str(Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk")
    if android:
        versions = (Path(android) / "ndk").glob("[0-9]*")
        ndks.extend(sorted(versions, key=lambda p: [int(s) for s in re.findall(r"\d+", p.name)], reverse=True))
    for root in ndks:
        tool = root / "toolchains/llvm/prebuilt/windows-x86_64/bin/dsymutil.exe"
        if tool.is_file():
            return tool
    raise FileNotFoundError("请配置 dsymutil.exe 路径，或提供已生成的 .dSYM。")


def make_symbols(binary: Path, output: Path, tool: Path | None = None) -> dict[str, Any]:
    validate_symbols(binary)
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"已有符号文件，请直接使用或指定新路径: {output}")
    utility = tool or _find_dsymutil()
    if not utility.is_file():
        raise FileNotFoundError(f"找不到 dsymutil 可执行文件: {utility}")
    help_text = subprocess.check_output([str(utility), "--help"], text=True, errors="replace", timeout=15)
    verify = "--verify-dwarf=output" if "--verify-dwarf" in help_text else "--verify"
    linker = ["--linker", "parallel"] if "--linker" in help_text else []
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        dsym = Path(tmp) / (binary.name + ".dSYM")
        while True:
            proc = subprocess.run(
                [str(utility), *linker, verify, str(binary), "-o", str(dsym)],
                text=True, encoding="utf-8", errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            if (
                proc.returncode and linker == ["--linker", "parallel"]
                and re.search(r"invalid DWARF linker type[^\n]*parallel[^\n]*llvm", proc.stdout, re.I)
            ):
                # LLVM 18 spells the new DWARF linker 'llvm'. Never retry an actual link/verification error.
                linker = ["--linker", "llvm"]
                continue
            break
        if proc.returncode or "no debug symbols in executable" in proc.stdout.lower():
            raise XCrossDeviceError(
                f"dsymutil 未能生成有效符号: {proc.stdout[-1400:]}",
                hint="请保留相同构建的 .o 和未 strip 的主程序，或使用构建机输出的匹配 dSYM。",
            )
        info = validate_symbols(binary, dsym)
        dsym.rename(output)
    return {
        "uuid": info["uuid"], "dsym": str(output), "dsymutil": str(utility),
        "linker": linker[-1] if linker else "default", "diagnostics": proc.stdout[-1200:],
    }


def build_command(config: dict[str, Any]) -> tuple[list[str], dict[str, str]]:
    root = repo_root()
    env = {"XCROSS_ROOT": str(root)}
    if config.get("profile"):
        env["XCROSS_PROFILE"] = config["profile"]
    if config.get("llvm_bin"):
        env["XCROSS_LLVM_BIN"] = str(config["llvm_bin"])
    if config.get("build_command"):
        return config["build_command"], env
    project = config.get("project")
    if not project:
        raise ValueError("build 需要 project 或 build_command。已有产物可直接从 stage 或 offline 开始。")
    if project.suffix.lower() == ".uproject":
        if not config.get("engine_root") or not config.get("target"):
            raise ValueError("UE 构建需要独立指定 engine_root、project 和 target。")
        sys.path.insert(0, str(root / "adapters/ue5"))
        sys.path.insert(0, str(root / "tools"))
        from ue_build import build_argv, build_env

        env.update(build_env(root, config.get("profile")))
        argv = build_argv(
            engine_root=config["engine_root"], project=project, target=config["target"],
            configuration=config.get("configuration", "Development"), ubt=config.get("ubt"),
            dotnet=config.get("dotnet"), extra_args=config.get("build_args"),
        )
        return argv, env
    if project.suffix.lower() not in (".xcodeproj", ".xcworkspace"):
        raise ValueError("请使用 .uproject、.xcodeproj、.xcworkspace 或显式 build_command。")
    project_flag = "-workspace" if project.suffix.lower() == ".xcworkspace" else "-project"
    argv = [
        sys.executable, str(root / "tools/xcross-xcodebuild/xcross_xcodebuild.py"), project_flag, str(project),
        "-sdk", "iphoneos", "-arch", "arm64", "-configuration", config.get("configuration", "Debug"),
        "--no-sign", "GCC_GENERATE_DEBUGGING_SYMBOLS=YES",
    ]
    for key, flag in (("profile", "--profile"), ("target", "-target"), ("build_dir", "--build-dir"),
                      ("engine_root", "--ue-root"), ("build_ipa", "--ipa-out"), ("bundle_id", "--bundle-id")):
        if config.get(key):
            argv += [flag, str(config[key])]
    extra = config.get("build_args", [])
    controlled = {"--ipa-out", "--dmg-out", "--out-dir", "--build-dir", "--plan-out", "--plan-only", "--inspect-only"}
    if any(arg.partition("=")[0] in controlled for arg in extra):
        raise ValueError("原生 build_args 不允许重定向输出或仅生成计划。请设置 build_ipa 和 build_dir。")
    if config.get("ipa") and not config.get("build_ipa"):
        # With an external package, the caller only needs the linked executable.
        argv.append("--no-pack")
    return argv + extra, env


def _check_outputs(config: dict[str, Any]) -> None:
    if "build_ipa" in config and config["build_ipa"].suffix.lower() != ".ipa":
        raise ValueError("build_ipa 应指向新的 .ipa 文件。")
    for key in ("build_ipa", "binary"):
        candidate = config.get(key)
        if candidate is None:
            continue
        for other in ("ipa", "signed_ipa", "output", "project", "dsym", "binary"):
            original = config.get(other)
            if key == other or original is None:
                continue
            if candidate.resolve() == original.resolve() or (
                candidate.exists() and original.exists() and candidate.samefile(original)
            ):
                raise ValueError(f"{key} 和 {other} 不能指向同一文件，避免覆盖已有产物。")


def _stamp(path: Path) -> tuple[int, int, int] | None:
    if not path.is_file():
        return None
    st = path.stat()
    return st.st_ino, st.st_mtime_ns, st.st_size


def run_step(action: str, config: dict[str, Any], quiet: bool) -> dict[str, Any]:
    if action == "fetch":
        if not config.get("fetch_command"):
            raise ValueError("没有配置 fetch_command。可直接指定本地 ipa 并跳过 fetch。")
        argv, env = config["fetch_command"], {}
    else:
        _check_outputs(config)
        if "llvm_bin" in config and not config["llvm_bin"].is_dir():
            raise FileNotFoundError(f"找不到 LLVM 目录: {config['llvm_bin']}")
        argv, env = build_command(config)
    expected = ("ipa",) if action == "fetch" else ("binary", "build_ipa")
    before = {key: _stamp(config[key]) for key in expected if key in config}
    # Drive tools through argv, never a composed shell string. Keep CI stdout as a single JSON value.
    with tempfile.TemporaryFile() as log:
        proc = subprocess.run(
            argv, cwd=config["cwd"], env={**os.environ, **env}, shell=False,
            stdout=log if quiet else None, stderr=subprocess.STDOUT if quiet else None,
        )
        if proc.returncode:
            log.seek(max(0, log.tell() - 3000))
            raise XCrossDeviceError(
                f"{action} 失败，退出码 {proc.returncode}", details={"tail": log.read().decode("utf-8", "replace")},
            )
    outputs = {}
    unchanged = []
    for key, stamp in before.items():
        after = _stamp(config[key])
        if after is None:
            raise FileNotFoundError(f"命令成功但找不到 {key}: {config[key]}")
        if stamp == after:
            unchanged.append(key)
        outputs[key] = str(config[key])
    return {
        "returncode": proc.returncode, "cwd": str(config["cwd"]), "tool": Path(argv[0]).name,
        "outputs": outputs, "unchanged_outputs": unchanged,
    }
