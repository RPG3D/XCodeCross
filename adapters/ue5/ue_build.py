"""Plan Windows UBT invocations without patching an engine or touching a project."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

_TOOLS = Path(__file__).resolve().parents[2] / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))


def _require_file(path: Path, label: str) -> Path:
    if not path.is_file():
        raise FileNotFoundError(f"{label} not found: {path}")
    return path.resolve()


def _find_dotnet(binaries: Path, ubt: Path) -> Path:
    # Prefer the host bundled with this engine, matching the UBT runtime when
    # multiple SDK generations coexist. Use numeric ordering (10 > 9).
    root = binaries / "ThirdParty" / "DotNet"
    config = ubt.with_suffix(".runtimeconfig.json")
    major = ""
    if config.is_file():
        options = json.loads(config.read_text(encoding="utf-8-sig")).get("runtimeOptions") or {}
        framework = options.get("framework") or {}
        version = framework.get("version") or (options.get("tfm") or "").removeprefix("net")
        major = version.partition(".")[0]

    def rank(path: Path) -> tuple[bool, tuple[int, ...], str]:
        versions = tuple(map(int, re.findall(r"\d+", path.name)))
        return bool(versions) and str(versions[0]) == major, versions, path.name

    if root.is_dir():
        versions = sorted(root.glob("[0-9]*"), key=rank, reverse=True)
        for base in [*versions, root]:
            for platform in ("win-x64", "Windows", ""):
                candidate = base / platform / "dotnet.exe"
                if candidate.is_file():
                    return candidate.resolve()
    dotnet_root = os.environ.get("DOTNET_ROOT")
    if dotnet_root and (Path(dotnet_root) / "dotnet.exe").is_file():
        return (Path(dotnet_root) / "dotnet.exe").resolve()
    system = shutil.which("dotnet")
    if system:
        return Path(system).resolve()
    raise FileNotFoundError(f"dotnet not found under {root} or on PATH. Supply an explicit dotnet path.")


def ubt_command(engine_root: Path, ubt: Path | None = None, dotnet: Path | None = None) -> list[str]:
    """Resolve the UBT executable or the dotnet/DLL pair for a supplied engine."""
    if not engine_root.is_dir():
        raise FileNotFoundError(f"Unreal Engine root not found: {engine_root}")
    engine = engine_root / "Engine"
    if not engine.is_dir() and engine_root.name.lower() == "engine":
        engine = engine_root
    binaries = engine / "Binaries"
    if ubt is None:
        base = binaries / "DotNET"
        candidates = (
            base / "UnrealBuildTool" / "UnrealBuildTool.dll",
            base / "UnrealBuildTool" / "UnrealBuildTool.exe",
            base / "UnrealBuildTool.exe",
            base / "UnrealBuildTool.dll",
            binaries / "Win64" / "UnrealBuildTool.exe",
        )
        ubt = next((p for p in candidates if p.is_file()), None)
        if ubt is None:
            raise FileNotFoundError(f"No built UnrealBuildTool under {base}. Supply a UBT .exe or .dll.")
    ubt = _require_file(ubt, "UnrealBuildTool")
    if ubt.suffix.lower() == ".exe":
        return [str(ubt)]
    if ubt.suffix.lower() != ".dll":
        raise ValueError("UnrealBuildTool must be an .exe or .dll")
    host = _require_file(dotnet, "dotnet") if dotnet is not None else _find_dotnet(binaries, ubt)
    return [str(host), str(ubt)]


def build_argv(
    *,
    engine_root: Path,
    project: Path,
    target: str,
    configuration: str = "Development",
    ubt: Path | None = None,
    dotnet: Path | None = None,
    extra_args: list[str] | None = None,
) -> list[str]:
    """Create argv for a symbol-bearing iOS device build. The project may be on another drive."""
    if project.suffix.lower() != ".uproject":
        raise ValueError("project must point to a .uproject file")
    project = _require_file(project, "Unreal project")
    if not target.strip() or not configuration.strip():
        raise ValueError("UBT target and configuration must be nonempty")
    args = extra_args or []
    for arg in args:
        if arg.lower() in (
            "-nodebuginfo",
            "-disabledebuginfo",
            "-debuginfo=none",
            "-strip",
            "-stripsymbols",
            "-forcedebuginfo=false",
            "-g0",
        ):
            raise ValueError(f"Argument conflicts with source debugging: {arg}")
    cmd = ubt_command(engine_root, ubt, dotnet)
    cmd.extend([target, "IOS", configuration, "-architecture=arm64", f"-project={project}"])
    if not any(arg.lower() == "-forcedebuginfo" for arg in args):
        cmd.append("-ForceDebugInfo")
    return cmd + args


def build_env(root: Path, profile: str | None = None) -> dict[str, str]:
    """Return child-only overrides. UBT needs explicit SDK paths even for a named profile."""
    from xcross_core.profile import load_profile

    root = root.resolve()
    selected = load_profile(profile, xcross_root=root)
    env = {"XCROSS_ROOT": str(root), "XCROSS_LOCAL_IOS": "1"}
    ref = profile or os.environ.get("XCROSS_PROFILE")
    if ref:
        path = Path(ref)
        env["XCROSS_PROFILE"] = (
            str(path.resolve()) if path.is_file() or (path / "profile.json").is_file() else ref
        )
    elif (selected.profile_dir / "profile.json").is_file():
        env["XCROSS_PROFILE"] = str(selected.profile_dir / "profile.json")
    for key, default in (
        ("XCROSS_IOS_SDK", selected.sdk_for("iphoneos").path),
        ("XCROSS_IOSSIM_SDK", selected.sdk_for("iphonesimulator").path),
        ("XCROSS_DARWIN_RT", selected.darwin_rt_dir),
    ):
        override = os.environ.get(key)
        if key == "XCROSS_IOS_SDK" and not override:
            override = os.environ.get("XCROSS_SDK")
        if override or default.is_dir():
            env[key] = str(Path(override).resolve() if override else default)
    return env
