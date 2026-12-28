#!/usr/bin/env python3
"""
XCodeCross BuildPlan IR Executor & build.ninja Generator (Native Windows)

Consumes a BuildPlan IR JSON (v1.0) produced by pbxproj_loader.py:
  1. Emits a clean, inspectable build.ninja under <build_dir>/build.ninja.
  2. Executes targets in topological order with either:
     - Built-in parallel incremental DAG executor (ThreadPoolExecutor + .d depfile
       + command-line hash stamps, zero external dependencies), OR
     - External `ninja` if --use-ninja is requested and installed.
  3. Compiles each (target, arch) slice with bin/xcross-{cc,cxx,ld,libtool,lipo}.exe
     using the active versioned Xcode Profile.
  4. Assembles macOS/iOS dynamic frameworks and invokes xcross_pack.py for application
     targets to produce signed .app + .ipa (iOS) or .app + .dmg (macOS).
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

_PROJ_DIR = Path(__file__).resolve().parent
_TOOLS_DIR = _PROJ_DIR.parent
_PACK_DIR = _TOOLS_DIR / "xcross-pack"
for _p in (str(_TOOLS_DIR), str(_PROJ_DIR), str(_PACK_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from xcross_core.profile import detect_xcross_root  # noqa: E402


def _ninja_esc(s: str) -> str:
    return s.replace("\\", "/").replace("$", "$$").replace(" ", "$ ").replace(":", "$:")


def _cmd_hash(cmd: list[str]) -> str:
    return hashlib.sha256("\0".join(cmd).encode("utf-8")).hexdigest()[:16]


def _parse_depfile(dep_path: Path) -> list[Path]:
    if not dep_path.exists():
        return []
    txt = dep_path.read_text(encoding="utf-8", errors="replace")
    txt = txt.replace("\\\r\n", " ").replace("\\\n", " ")
    if ":" not in txt:
        return []
    rhs = txt.split(":", 1)[1]
    deps: list[Path] = []
    # Split respecting escaped spaces (\ )
    cur = []
    i = 0
    while i < len(rhs):
        if rhs[i] == "\\" and i + 1 < len(rhs) and rhs[i + 1] == " ":
            cur.append(" ")
            i += 2
        elif rhs[i].isspace():
            if cur:
                deps.append(Path("".join(cur)))
                cur = []
            i += 1
        else:
            cur.append(rhs[i])
            i += 1
    if cur:
        deps.append(Path("".join(cur)))
    return deps


def _needs_rebuild(out_file: Path, inputs: list[Path], cmd: list[str], dep_file: Path | None = None) -> bool:
    if not out_file.exists():
        return True
    stamp = out_file.with_suffix(out_file.suffix + ".cmdhash")
    h = _cmd_hash(cmd)
    if not stamp.exists() or stamp.read_text(encoding="utf-8").strip() != h:
        return True
    out_mtime = out_file.stat().st_mtime
    for inp in inputs:
        if inp.exists() and inp.stat().st_mtime > out_mtime:
            return True
    if dep_file and dep_file.exists():
        for dep in _parse_depfile(dep_file):
            if dep.exists() and dep.stat().st_mtime > out_mtime:
                return True
    return False


def _record_stamp(out_file: Path, cmd: list[str]) -> None:
    stamp = out_file.with_suffix(out_file.suffix + ".cmdhash")
    stamp.write_text(_cmd_hash(cmd), encoding="utf-8")


def _min_ver_flag(platform_key: str, min_os: str) -> str:
    if platform_key == "macosx":
        return f"-mmacosx-version-min={min_os}"
    if platform_key == "iphonesimulator":
        return f"-mios-simulator-version-min={min_os}"
    return f"-miphoneos-version-min={min_os}"


def _build_compile_cmd(
    bin_dir: Path,
    profile_name: str,
    platform_key: str,
    target: dict[str, Any],
    unit: dict[str, Any],
    arch: str,
    obj_path: Path,
    dep_path: Path,
) -> list[str]:
    src = Path(unit["file"])
    ext = src.suffix.lower()
    is_cxx = ext in (".cc", ".cpp", ".cxx", ".mm")
    is_objc = ext in (".m", ".mm")
    tool = bin_dir / ("xcross-cxx.exe" if is_cxx else "xcross-cc.exe")

    cmd: list[str] = [
        str(tool),
        f"--xcross-profile={profile_name}",
        "-arch", arch,
        _min_ver_flag(platform_key, target["min_os"]),
        "-c",
        "-MMD", "-MF", str(dep_path),
    ]
    opt = str(target.get("opt_level", "2")).strip()
    if opt:
        cmd.append(f"-O{opt}" if not opt.startswith("-O") else opt)
    if target.get("debug_info"):
        cmd.append("-g")

    if is_cxx:
        cxx_std = target.get("cxx_std", "gnu++20")
        if cxx_std and cxx_std != "compiler-default":
            cmd.append(f"-std={cxx_std}")
    elif ext in (".c", ".m"):
        c_std = target.get("c_std", "gnu11")
        if c_std and c_std != "compiler-default":
            cmd.append(f"-std={c_std}")

    if is_objc and target.get("enable_arc", True):
        cmd.append("-fobjc-arc")

    if target.get("enable_modules"):
        cmd.append("-fmodules")

    if target["kind"] in ("dynamic_library", "framework"):
        cmd.append("-fPIC")

    for d in target.get("defines", []):
        cmd.append(f"-D{d}" if not d.startswith("-D") else d)
    for inc in target.get("header_search_paths", []):
        cmd.extend(["-I", inc])
    for fwp in target.get("framework_search_paths", []):
        cmd.extend(["-F", fwp])

    cmd.extend(target.get("other_cflags", []))
    if is_cxx:
        cmd.extend(target.get("other_cxxflags", []))

    per_file = str(unit.get("compiler_flags", "")).strip()
    if per_file:
        try:
            cmd.extend(shlex.split(per_file, posix=True))
        except ValueError:
            cmd.extend(per_file.split())

    cmd.extend([str(src), "-o", str(obj_path)])
    return cmd


def _link_with_objects(prefix: list[str], objects: list[Path], suffix: list[str]) -> list[str]:
    cmd = [*prefix, *map(str, objects), *suffix]
    # CreateProcessW allows 32,767 UTF-16 units. Leave room for driver-added SDK flags.
    if not objects or len(subprocess.list2cmdline(cmd).encode("utf-16-le")) < 30_000 * 2:
        return cmd

    # Both executors place objects together under the target's per-arch build directory.
    # A changed list must also change the link command for Ninja and .cmdhash stamps.
    data = "".join(f'"{obj.as_posix()}"\n' for obj in objects).encode("utf-8")
    rsp = objects[0].parent / f"objects-{hashlib.sha256(data).hexdigest()[:16]}.rsp"
    if not rsp.is_file() or rsp.read_bytes() != data:
        rsp.parent.mkdir(parents=True, exist_ok=True)
        rsp.write_bytes(data)
    return [*prefix, f"@{rsp}", *suffix]


def _build_link_cmd(
    bin_dir: Path,
    profile_name: str,
    platform_key: str,
    target: dict[str, Any],
    arch: str,
    obj_files: list[Path],
    out_bin: Path,
) -> list[str]:
    kind = target["kind"]
    if kind == "static_library":
        libtool = bin_dir / "xcross-libtool.exe"
        return _link_with_objects([str(libtool), "-static", "-o", str(out_bin)], obj_files, [])

    ld_tool = bin_dir / "xcross-ld.exe"
    cmd: list[str] = [
        str(ld_tool),
        f"--xcross-profile={profile_name}",
        "-arch", arch,
        _min_ver_flag(platform_key, target["min_os"]),
    ]

    if kind == "dynamic_library":
        cmd.append("-dynamiclib")
        cmd.extend(["-install_name", f"@rpath/{Path(target['output_path']).name}"])
    elif kind == "framework":
        fw_name = target["product_name"]
        cmd.append("-dynamiclib")
        if platform_key == "macosx":
            cmd.extend(["-install_name", f"@rpath/{fw_name}.framework/Versions/A/{fw_name}"])
        else:
            cmd.extend(["-install_name", f"@rpath/{fw_name}.framework/{fw_name}"])

    # Default @rpath for apps that embed frameworks
    rpaths = list(target.get("rpaths", []))
    if kind == "application":
        default_rpath = "@executable_path/../Frameworks" if platform_key == "macosx" else "@executable_path/Frameworks"
        if default_rpath not in rpaths:
            rpaths.append(default_rpath)
    for rp in rpaths:
        cmd.extend(["-Wl,-rpath," + rp])

    for fwp in target.get("framework_search_paths", []):
        cmd.extend(["-F", fwp])
    for libp in target.get("library_search_paths", []):
        cmd.extend(["-L", libp])

    # Object files MUST precede static libraries for ld64.lld archive resolution!
    suffix = list(target.get("local_libs", []))

    for fw in target.get("system_frameworks", []):
        suffix.extend(["-framework", fw])
    for lib in target.get("system_libs", []):
        suffix.append(f"-l{lib}")

    suffix.extend(target.get("other_ldflags", []))
    suffix.extend(["-o", str(out_bin)])
    return _link_with_objects(cmd, obj_files, suffix)


def _assemble_framework_bundle(
    target: dict[str, Any],
    platform_key: str,
    macho_bin: Path,
    fw_bundle_dir: Path,
) -> Path:
    """Assemble a compliant iOS (flat) or macOS (versioned Versions/A) .framework bundle."""
    fw_name = target["product_name"]
    if fw_bundle_dir.exists():
        shutil.rmtree(fw_bundle_dir)

    info_data = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleExecutable": fw_name,
        "CFBundleIdentifier": target["bundle_id"],
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": fw_name,
        "CFBundlePackageType": "FMWK",
        "CFBundleShortVersionString": target.get("marketing_version", "1.0.0"),
        "CFBundleVersion": target.get("build_number", "1"),
    }

    if platform_key == "macosx":
        ver_a = fw_bundle_dir / "Versions" / "A"
        res_dir = ver_a / "Resources"
        res_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(macho_bin, ver_a / fw_name)
        with open(res_dir / "Info.plist", "wb") as f:
            plistlib.dump(info_data, f, fmt=plistlib.FMT_XML)
        # On Windows without admin, copy top-level pointers or link files
        # Note: rcodesign & macOS accept standard Versions/A layout; create symlinks if permitted, else copies
        for link_p, target_rel in [
            (fw_bundle_dir / "Versions" / "Current", "A"),
            (fw_bundle_dir / fw_name, f"Versions/Current/{fw_name}"),
            (fw_bundle_dir / "Resources", "Versions/Current/Resources"),
        ]:
            try:
                os.symlink(target_rel, link_p, target_is_directory=(link_p.name in ("Current", "Resources")))
            except OSError:
                src_real = (fw_bundle_dir / "Versions" / "A") if link_p.name == "Current" else (ver_a / link_p.name)
                if src_real.is_dir():
                    shutil.copytree(src_real, link_p, dirs_exist_ok=True)
                else:
                    shutil.copy2(src_real, link_p)
    else:
        fw_bundle_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(macho_bin, fw_bundle_dir / fw_name)
        with open(fw_bundle_dir / "Info.plist", "wb") as f:
            plistlib.dump(info_data, f, fmt=plistlib.FMT_BINARY)
    return fw_bundle_dir


def emit_build_ninja(plan: dict[str, Any], xcross_root: Path) -> Path:
    """Emit an inspectable, executable build.ninja for the BuildPlan IR."""
    build_dir = Path(plan["build_dir"])
    build_dir.mkdir(parents=True, exist_ok=True)
    ninja_path = build_dir / "build.ninja"
    bin_dir = xcross_root / "bin"
    profile_name = plan["profile"].get("ref") or plan["profile"]["name"]
    platform_key = plan["platform"]

    lines: list[str] = [
        "# Auto-generated by XCodeCross xcross-proj (BuildPlan IR v1.0)",
        f"# Project  : {plan['project']}",
        f"# Profile  : {profile_name} (Xcode {plan['profile'].get('xcode_version', '')})",
        f"# Platform : {platform_key}  Config: {plan['configuration']}",
        "",
        "rule run_cmd",
        "  command = $cmd",
        "  description = $desc",
        "",
        "rule cc_dep",
        "  command = $cmd",
        "  depfile = $depfile",
        "  deps = gcc",
        "  description = $desc",
        "",
    ]

    for t in plan["targets"]:
        if t.get("kind") in ("legacy", "aggregate", "metal_library"):
            continue
        archs = t["archs"]
        obj_root = Path(t["obj_dir"])
        slice_bins: list[Path] = []
        for arch in archs:
            arch_objs: list[Path] = []
            for idx, u in enumerate(t["compile_units"]):
                src = Path(u["file"])
                obj = obj_root / arch / f"{idx:03d}_{src.stem}.o"
                dep = obj.with_suffix(".d")
                cmd = _build_compile_cmd(bin_dir, profile_name, platform_key, t, u, arch, obj, dep)
                cmd_str = subprocess.list2cmdline(cmd)
                lines.append(f"build {_ninja_esc(str(obj))}: cc_dep {_ninja_esc(str(src))}")
                lines.append(f"  cmd = {cmd_str}")
                lines.append(f"  depfile = {_ninja_esc(str(dep))}")
                lines.append(f"  desc = [{t['name']}:{arch}] CC {src.name}")
                arch_objs.append(obj)

            out_final = Path(t["output_path"])
            if t["kind"] == "framework":
                slice_bin = Path(t["built_products_dir"]) / f"._{t['product_name']}_{arch}.dylib"
            elif len(archs) == 1:
                slice_bin = out_final
            else:
                slice_bin = Path(str(out_final) + f".{arch}")

            link_cmd = _build_link_cmd(bin_dir, profile_name, platform_key, t, arch, arch_objs, slice_bin)
            in_str = " ".join(_ninja_esc(str(o)) for o in arch_objs)
            lines.append(f"build {_ninja_esc(str(slice_bin))}: run_cmd {in_str}")
            lines.append(f"  cmd = {subprocess.list2cmdline(link_cmd)}")
            lines.append(f"  desc = [{t['name']}:{arch}] LINK {slice_bin.name}")
            slice_bins.append(slice_bin)

        if len(slice_bins) > 1 and t["kind"] != "framework":
            out_final = Path(t["output_path"])
            lipo_cmd = [str(bin_dir / "xcross-lipo.exe"), "-create"] + [str(s) for s in slice_bins] + ["-output", str(out_final)]
            in_str = " ".join(_ninja_esc(str(s)) for s in slice_bins)
            lines.append(f"build {_ninja_esc(str(out_final))}: run_cmd {in_str}")
            lines.append(f"  cmd = {subprocess.list2cmdline(lipo_cmd)}")
            lines.append(f"  desc = [{t['name']}] LIPO {out_final.name}")

    ninja_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ninja_path


def _run_checked(cmd: list[str], desc: str, verbose: bool = False) -> None:
    if verbose:
        print(f"  [cmd] {' '.join(cmd)}", flush=True)
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError(
            f"{desc} failed (rc={res.returncode}):\nCMD: {' '.join(cmd)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )


def execute_build_plan(
    plan: dict[str, Any],
    xcross_root: Path | None = None,
    jobs: int = 8,
    pack_app: bool = True,
    out_dir: Path | None = None,
    ipa_out: Path | None = None,
    dmg_out: Path | None = None,
    make_dmg: bool = False,
    hardened_runtime: bool | None = None,
    p12_file: Path | None = None,
    p12_password_file: Path | None = None,
    mobileprovision: Path | None = None,
    adhoc: bool = True,
    no_sign: bool = False,
    notarize: bool = False,
    api_key_path: Path | None = None,
    extra_resources: list[Path] | None = None,
    verbose: bool = False,
) -> dict[str, Any]:
    root = (xcross_root or detect_xcross_root()).resolve()
    bin_dir = root / "bin"
    pack_script = root / "tools" / "xcross-pack" / "xcross_pack.py"
    tpl_dir = root / "templates" / "ios-minimal"

    profile_name = plan["profile"].get("ref") or plan["profile"]["name"]
    platform_key = plan["platform"]
    build_dir = Path(plan["build_dir"])
    build_dir.mkdir(parents=True, exist_ok=True)

    # Save BuildPlan IR & build.ninja for traceability / CI reproducibility
    plan_json_path = build_dir / "buildplan.json"
    plan_json_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    ninja_path = emit_build_ninja(plan, root)

    t0 = time.time()
    outputs: dict[str, Any] = {
        "buildplan": str(plan_json_path),
        "build_ninja": str(ninja_path),
        "targets": {},
    }

    for t in plan["targets"]:
        kind = t.get("kind", "")
        tname = t["name"]
        if kind in ("legacy", "aggregate", "metal_library"):
            print(f"[plan] Skipping non-native target '{tname}' (kind={kind})")
            continue

        archs = t["archs"]
        obj_root = Path(t["obj_dir"])
        built_products_dir = Path(t["built_products_dir"])
        built_products_dir.mkdir(parents=True, exist_ok=True)
        out_final = Path(t["output_path"])

        # 1) Parallel incremental compilation across all (arch, unit) pairs
        compile_tasks: list[tuple[list[str], Path, list[Path], Path, str]] = []
        objs_by_arch: dict[str, list[Path]] = {a: [] for a in archs}

        for arch in archs:
            (obj_root / arch).mkdir(parents=True, exist_ok=True)
            for idx, u in enumerate(t["compile_units"]):
                src = Path(u["file"])
                obj = obj_root / arch / f"{idx:03d}_{src.stem}.o"
                dep = obj.with_suffix(".d")
                cmd = _build_compile_cmd(bin_dir, profile_name, platform_key, t, u, arch, obj, dep)
                objs_by_arch[arch].append(obj)
                if _needs_rebuild(obj, [src], cmd, dep):
                    compile_tasks.append((cmd, obj, [src], dep, f"[{tname}:{arch}] {src.name}"))

        if compile_tasks:
            print(f"[compile] {tname}: compiling {len(compile_tasks)} unit(s) across {','.join(archs)} (jobs={jobs})...")
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
                futs = {}
                for cmd, obj, _inps, _dep, desc in compile_tasks:
                    futs[ex.submit(_run_checked, cmd, desc, verbose)] = (obj, cmd, desc)
                for fut in concurrent.futures.as_completed(futs):
                    obj, cmd, desc = futs[fut]
                    fut.result()
                    _record_stamp(obj, cmd)
        else:
            print(f"[compile] {tname}: all {sum(len(v) for v in objs_by_arch.values())} object(s) up to date.")

        # 2) Link each arch slice
        slice_outputs: list[Path] = []
        for arch in archs:
            arch_objs = objs_by_arch[arch]
            if kind == "framework":
                slice_out = built_products_dir / f"._{t['product_name']}_{arch}.dylib"
            elif len(archs) == 1:
                slice_out = out_final
            else:
                slice_out = Path(str(out_final) + f".{arch}")

            link_cmd = _build_link_cmd(bin_dir, profile_name, platform_key, t, arch, arch_objs, slice_out)
            link_inputs = list(arch_objs) + [Path(p) for p in t.get("local_libs", [])]
            if _needs_rebuild(slice_out, link_inputs, link_cmd):
                print(f"[link] [{tname}:{arch}] -> {slice_out.name}")
                _run_checked(link_cmd, f"[{tname}:{arch}] LINK", verbose)
                _record_stamp(slice_out, link_cmd)
            slice_outputs.append(slice_out)

        # 3) Multi-arch lipo merge (if >1 arch)
        if kind == "framework":
            merged_dylib = built_products_dir / f"._{t['product_name']}_merged.dylib"
            if len(slice_outputs) == 1:
                shutil.copy2(slice_outputs[0], merged_dylib)
            else:
                lipo_cmd = [str(bin_dir / "xcross-lipo.exe"), "-create"] + [str(s) for s in slice_outputs] + ["-output", str(merged_dylib)]
                print(f"[lipo] [{tname}] merging {','.join(archs)} -> {t['product_name']}.framework")
                _run_checked(lipo_cmd, f"[{tname}] LIPO", verbose)
            _assemble_framework_bundle(t, platform_key, merged_dylib, out_final)
            merged_dylib.unlink(missing_ok=True)
        elif len(slice_outputs) > 1:
            lipo_cmd = [str(bin_dir / "xcross-lipo.exe"), "-create"] + [str(s) for s in slice_outputs] + ["-output", str(out_final)]
            if _needs_rebuild(out_final, slice_outputs, lipo_cmd):
                print(f"[lipo] [{tname}] merging {','.join(archs)} -> {out_final.name}")
                _run_checked(lipo_cmd, f"[{tname}] LIPO", verbose)
                _record_stamp(out_final, lipo_cmd)

        target_result: dict[str, Any] = {
            "kind": kind,
            "archs": archs,
            "binary": str(out_final),
        }

        # 4) Application packaging (.app + .ipa / .dmg) via xcross_pack.py
        if kind == "application" and pack_app and tname == plan["root_target"]:
            pack_out_dir = (out_dir or (build_dir / "dist")).resolve()
            pack_cmd = [
                sys.executable,
                str(pack_script),
                "--binary", str(out_final),
                "--app-name", t["product_name"],
                "--bundle-id", t["bundle_id"],
                "--out-dir", str(pack_out_dir),
                "--version", t["marketing_version"],
                "--build-number", t["build_number"],
                "--platform", platform_key,
                "--profile", profile_name,
            ]
            if platform_key == "macosx":
                pack_cmd.extend(["--min-macos", t["min_os"]])
                if dmg_out:
                    pack_cmd.extend(["--dmg-out", str(dmg_out)])
                elif make_dmg:
                    pack_cmd.append("--dmg")
                use_hr = hardened_runtime if hardened_runtime is not None else bool(t.get("hardened_runtime"))
                if use_hr:
                    pack_cmd.append("--hardened-runtime")
                if t.get("icon_file"):
                    pack_cmd.extend(["--icon", t["icon_file"]])
            else:
                pack_cmd.extend(["--min-ios", t["min_os"]])
                if ipa_out:
                    pack_cmd.extend(["--ipa-out", str(ipa_out)])
                if tpl_dir.exists():
                    pack_cmd.extend(["--template-dir", str(tpl_dir)])

            if t.get("info_plist"):
                pack_cmd.extend(["--base-plist", t["info_plist"]])
            if t.get("entitlements"):
                pack_cmd.extend(["--entitlements", t["entitlements"]])
            for r in t.get("resources", []):
                pack_cmd.extend(["--resource", r])
            for r in (extra_resources or []):
                pack_cmd.extend(["--resource", str(r)])
            for xcfw in t.get("xcframeworks", []):
                pack_cmd.extend(["--xcframework", xcfw])
            for fw in t.get("embed_frameworks", []):
                pack_cmd.extend(["--framework", fw])

            if mobileprovision:
                pack_cmd.extend(["--mobileprovision", str(mobileprovision)])
            if no_sign:
                pack_cmd.append("--no-sign")
            elif p12_file:
                pack_cmd.extend(["--p12-file", str(p12_file)])
                if p12_password_file:
                    pack_cmd.extend(["--p12-password-file", str(p12_password_file)])
            elif adhoc:
                pack_cmd.append("--adhoc")

            if notarize and api_key_path:
                pack_cmd.extend(["--notarize", "--api-key-path", str(api_key_path)])

            print(f"[pack] Packaging {t['product_name']} ({platform_key}) -> {pack_out_dir}")
            subprocess.run(pack_cmd, check=True)

            if platform_key == "macosx":
                target_result["app"] = str(pack_out_dir / f"{t['product_name']}.app")
                if dmg_out:
                    target_result["dmg"] = str(dmg_out)
                elif make_dmg:
                    target_result["dmg"] = str(pack_out_dir / f"{t['product_name']}.dmg")
            else:
                target_result["app"] = str(pack_out_dir / "Payload" / f"{t['product_name']}.app")
                target_result["ipa"] = str(ipa_out or (pack_out_dir / f"{t['product_name']}.ipa"))

        outputs["targets"][tname] = target_result

    outputs["elapsed_sec"] = round(time.time() - t0, 2)
    return outputs
