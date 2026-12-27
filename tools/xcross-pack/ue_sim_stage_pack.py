#!/usr/bin/env python3
"""Parameterized UAT Stage + xcross_pack + IPA verifier for XCodeCross UE iOS Simulator builds.

Replaces the hardcoded stage_and_pack_uat.py for arbitrary UE projects/targets.

Typical flows:
  Full Stage + Pack + Verify:
    python ue_sim_stage_pack.py --project-dir <dir> --engine-dir <engine_root> \
        --target <TargetName> --bundle-id <id> --app-name <AppName> \
        --work-dir <work_root> --ipa-out <out.ipa>

  Fast repack after pure C++ recompile (skips UAT stage, reuses prepared pack tree):
    python ue_sim_stage_pack.py ... --repack-only

  Verify an existing IPA only:
    python ue_sim_stage_pack.py --project-dir <dir> --app-name <AppName> \
        --ipa <existing.ipa> --verify-only
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

XCROSS_ROOT = Path(r"D:\XCodeCross")


def find_uproject(project_dir: Path) -> Path:
    ups = sorted(project_dir.glob("*.uproject"))
    if not ups:
        raise FileNotFoundError(f"No .uproject in {project_dir}")
    return ups[0]


def get_game_default_map(project_dir: Path) -> str | None:
    ini = project_dir / "Config" / "DefaultEngine.ini"
    if not ini.is_file():
        return None
    txt = ini.read_text(encoding="utf-8-sig", errors="replace")
    m = re.search(r"(?mi)^\s*GameDefaultMap\s*=\s*([^\s;]+)", txt)
    return m.group(1).strip() if m else None


def map_asset_to_staged(proj_name_lower: str, map_ref: str | None) -> str | None:
    """Map '/Game/Maps/Foo.Foo' or '/Engine/...' to cookeddata relative path (lowercase, .umap)."""
    if not map_ref:
        return None
    pkg = map_ref.split(".")[0]
    if pkg.startswith("/Game/"):
        rel = f"{proj_name_lower}/content/" + pkg[len("/Game/"):]
    elif pkg.startswith("/Engine/"):
        rel = "engine/content/" + pkg[len("/Engine/"):]
    else:
        return None  # plugin mount point; verified via manifest instead
    return "cookeddata/" + rel.lower() + ".umap"


def ensure_cvar_in_engine_ini(path: Path, cvar: str, value: str) -> None:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    key_pat = re.escape(cvar).replace(r"\.", r"\s*\.\s*")
    text = re.sub(rf"(?mi)^\s*{key_pat}\s*=.*\r?\n?", "", text)
    m = re.search(r"(?mi)^\[ConsoleVariables\]\s*$", text)
    if m:
        insert_pos = m.end()
        text = text[:insert_pos] + f"\n{cvar}={value}" + text[insert_pos:]
    else:
        if not text.endswith("\n"):
            text += "\n"
        text += f"\n[ConsoleVariables]\n{cvar}={value}\n"
    path.write_text(text, encoding="utf-8")


def ensure_cvar_in_deviceprofiles(path: Path, cvar: str, value: str) -> None:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if re.search(rf"(?mi)^\s*\+?CVars\s*=\s*{re.escape(cvar)}={re.escape(value)}\s*$", text):
        return
    m = re.search(r"(?mi)^\[IOS DeviceProfile\]\s*$", text)
    if m:
        insert_pos = m.end()
        text = text[:insert_pos] + f"\n+CVars={cvar}={value}" + text[insert_pos:]
    else:
        if not text.endswith("\n"):
            text += "\n"
        text += f"\n[IOS DeviceProfile]\n+CVars={cvar}={value}\n"
    path.write_text(text, encoding="utf-8")


def run_uat_stage(engine_dir: Path, uproject: Path, target: str, client_config: str, arch: str, log_path: Path) -> Path:
    uat_dll = engine_dir / "Engine" / "Binaries" / "DotNET" / "AutomationTool" / "AutomationTool.dll"
    dotnet_dir = engine_dir / "Engine" / "Binaries" / "ThirdParty" / "DotNet" / "8.0.300" / "win-x64"
    if not uat_dll.is_file():
        raise FileNotFoundError(f"AutomationTool.dll missing (build AutomationTool first): {uat_dll}")
    if not (dotnet_dir / "dotnet.exe").is_file():
        # fallback to engine's bundled dotnet layout if version folder differs
        base_dt = engine_dir / "Engine" / "Binaries" / "ThirdParty" / "DotNet"
        cands = sorted(base_dt.glob("*/win-x64/dotnet.exe")) if base_dt.is_dir() else []
        if cands:
            dotnet_dir = cands[0].parent
        else:
            raise FileNotFoundError(f"dotnet.exe not found under {base_dt}")

    env = os.environ.copy()
    env["XCROSS_ROOT"] = str(XCROSS_ROOT)
    env["XCROSS_LOCAL_IOS"] = "1"
    env["uebp_CodeSignWhenStaging"] = "0"
    env["DOTNET_ROOT"] = str(dotnet_dir)
    env["PATH"] = str(dotnet_dir) + os.pathsep + env.get("PATH", "")

    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(dotnet_dir / "dotnet.exe"), str(uat_dll),
        f"-ScriptsForProject={uproject}", "BuildCookRun", f"-project={uproject}",
        "-platform=IOS", f"-target={target}", f"-clientconfig={client_config}",
        f"-clientarchitecture={arch}", "-stage", "-skipcook", "-nopak",
        "-nobuild", "-skipbuildclient", "-skipbuildeditor", "-nocompileeditor",
        "-unattended", "-nopause", "-utf8output", f"-log={log_path}",
    ]
    print("[stage] Running:", " ".join(cmd[:4]), "...")
    p = subprocess.run(cmd, env=env, capture_output=True, timeout=1800)
    out = p.stdout.decode("utf-8", errors="replace")
    if p.returncode != 0:
        tail = "\n".join(out.splitlines()[-40:])
        raise RuntimeError(f"UAT stage failed rc={p.returncode}:\n{tail}")
    return uproject.parent / "Saved" / "StagedBuilds" / "IOS"


def prepare_pack_root(project_dir: Path, uproject: Path, target: str, uat_stage: Path, pack_root: Path, no_early_zpass: bool, allow_metal_only: bool) -> None:
    if pack_root.exists():
        shutil.rmtree(pack_root)
    shutil.copytree(uat_stage, pack_root)
    proj_lower = uproject.stem.lower()

    if not no_early_zpass:
        for ini_rel in [
            f"cookeddata/{proj_lower}/config/defaultengine.ini",
            "cookeddata/engine/config/baseengine.ini",
            f"cookeddata/{proj_lower}/config/ios/iosengine.ini",
        ]:
            p = pack_root / ini_rel
            if p.is_file():
                ensure_cvar_in_engine_ini(p, "r.Mobile.EarlyZPass", "1")
        for dp in pack_root.rglob("*deviceprofiles.ini"):
            ensure_cvar_in_deviceprofiles(dp, "r.Mobile.EarlyZPass", "1")

    for f in pack_root.glob("Manifest_*_IOS.txt"):
        f.unlink()

    staging_manifests = sorted((project_dir / "Intermediate" / "Staging" / "IOS").glob("*.upluginmanifest")) if (project_dir / "Intermediate" / "Staging" / "IOS").is_dir() else []
    manifest_src = None
    for cand in [project_dir / "Intermediate" / "Staging" / "IOS" / f"{target}.upluginmanifest",
                 project_dir / "Intermediate" / "Staging" / "IOS" / f"{uproject.stem}.upluginmanifest"]:
        if cand.is_file():
            manifest_src = cand
            break
    if manifest_src is None and staging_manifests:
        manifest_src = staging_manifests[0]

    if manifest_src is not None:
        manifest_dst = pack_root / "cookeddata" / proj_lower / "plugins" / (manifest_src.stem.lower() + ".upluginmanifest")
        manifest_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(manifest_src, manifest_dst)
        manifest = json.loads(manifest_dst.read_text(encoding="utf-8-sig"))
        entries = manifest.get("Contents", [])
        print(f"[stage] upluginmanifest={manifest_src.name} entries={len(entries)}")
        missing_plugins = []
        for entry in entries:
            rel = entry["File"].replace("\\", "/")
            while rel.startswith("../"):
                rel = rel[3:]
            target_p = pack_root / "cookeddata" / rel.lower()
            if not target_p.is_file():
                missing_plugins.append((entry["File"], str(target_p)))
        if missing_plugins:
            raise RuntimeError(f"{len(missing_plugins)} upluginmanifest Contents missing, sample: {missing_plugins[:8]}")
    else:
        print("[stage] WARN: no .upluginmanifest found under Intermediate/Staging/IOS (ok only if no plugins)")

    cmdline = f'-project="../../../{uproject.stem}/{uproject.stem}.uproject" -NoPak\n'
    (pack_root / "uecommandline.txt").write_text(cmdline, encoding="utf-8")

    non_lower = []
    for p in pack_root.rglob("*"):
        rel = p.relative_to(pack_root)
        if any(part != part.lower() for part in rel.parts):
            non_lower.append(str(rel))
    if non_lower:
        raise RuntimeError(f"{len(non_lower)} non-lowercase staged paths found, sample: {non_lower[:15]}")
    print("[stage] prepare_pack_root done (all paths lowercase, plugin contents verified)")


def verify_ipa(ipa_path: Path, app_name: str, uproject: Path, no_early_zpass: bool, allow_metal_only: bool) -> dict:
    proj_lower = uproject.stem.lower()
    with zipfile.ZipFile(ipa_path, "r") as zf:
        names = set(zf.namelist())
        app_prefix = f"Payload/{app_name}.app/"
        cd_prefix = app_prefix + "cookeddata/"
        if app_prefix + "Info.plist" not in names:
            raise AssertionError(f"Info.plist missing at {app_prefix}Info.plist; available top prefixes: {sorted({n.split('/')[1] for n in names if n.startswith('Payload/') and n.count('/')>=2})[:5]}")
        bad_case = [n for n in names if n.startswith(cd_prefix) and not n.endswith("/") and any(c.isupper() for c in n[len(cd_prefix):])]
        assert not bad_case, f"Uppercase chars in cookeddata entries: {bad_case[:10]}"

        required = [
            app_prefix + app_name,
            app_prefix + "Info.plist",
            app_prefix + "uecommandline.txt",
            cd_prefix + "engine/config/baseengine.ini",
            cd_prefix + f"{proj_lower}/config/defaultengine.ini",
            cd_prefix + f"{proj_lower}/{proj_lower}.uproject",
            cd_prefix + f"{proj_lower}/assetregistry.bin",
        ]
        if not allow_metal_only:
            pass
        # Shader cache: require at least one metal shader cache file (sim or metal)
        shader_caches = [n for n in names if n.startswith(cd_prefix + "engine/") and ("globalshadercache-metal" in n.lower()) and n.endswith(".bin")]
        for r in required:
            assert r in names, f"Missing required IPA entry: {r}"
        if not shader_caches:
            raise AssertionError("No globalshadercache-metal*.bin found under cookeddata/engine/")
        if not allow_metal_only and not no_early_zpass:
            # Prefer metal_sim cache present when sim shaders were cooked
            sim_caches = [n for n in shader_caches if "metal_sim" in n.lower()]
            if not sim_caches:
                raise AssertionError("metal_sim global shader cache missing (pass --allow-metal-only only for SP_METAL builds like UE4)")

        icu_files = [n for n in names if "internationalization/icudt" in n and not n.endswith("/")]
        assert icu_files, "ICU data files missing"

        cmdline_txt = zf.read(app_prefix + "uecommandline.txt").decode("utf-8", errors="replace")
        assert "-NoPak" in cmdline_txt and ".uproject" in cmdline_txt, f"Bad uecommandline.txt: {cmdline_txt!r}"
        assert cmdline_txt.endswith("\n"), "uecommandline.txt should end with a single newline"

        de = zf.read(cd_prefix + f"{proj_lower}/config/defaultengine.ini").decode("utf-8", errors="replace")
        if not no_early_zpass:
            assert "r.mobile.earlyzpass=1" in de.lower().replace(" ", ""), "r.Mobile.EarlyZPass=1 missing in staged DefaultEngine.ini"

        map_ref = get_game_default_map(project_dir=uproject.parent)
        staged_map = map_asset_to_staged(proj_lower, map_ref)
        map_present = True
        staged_full = None
        if staged_map:
            staged_full = app_prefix + staged_map
            map_present = staged_full in names
            if not map_present:
                maps_avail = sorted(n for n in names if n.endswith(".umap"))[:30]
                raise AssertionError(f"GameDefaultMap {map_ref} -> {staged_full} missing in IPA. Sample cooked umaps: {maps_avail}")

        all_umaps = [n for n in names if n.endswith(".umap")]
        assert all_umaps, "No .umap files cooked into IPA"

    return {
        "ok": True,
        "ipa_size_bytes": ipa_path.stat().st_size,
        "entries": len(names),
        "shader_caches": sorted(shader_caches),
        "icu_files_count": len(icu_files),
        "umap_count": len(all_umaps),
        "game_default_map": map_ref,
        "game_default_map_ipa_entry": staged_full,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="UAT Stage + Pack + Verify for iOS Simulator IPA")
    ap.add_argument("--project-dir", type=Path, required=True)
    ap.add_argument("--engine-dir", type=Path, default=Path(r"D:\UE\UnrealEngineSourceCode"))
    ap.add_argument("--target", default=None, help="UBT/UAT target name (default: uproject stem; BP-only often UnrealGame)")
    ap.add_argument("--bundle-id", default=None)
    ap.add_argument("--app-name", default=None, help=".app bundle name without extension (default: uproject stem)")
    ap.add_argument("--client-config", default="Development")
    ap.add_argument("--client-architecture", default="iossimulator")
    ap.add_argument("--binary", type=Path, default=None, help="Path to linked Mach-O executable (default: <proj>/Binaries/IOS/<target>)")
    ap.add_argument("--work-dir", type=Path, default=None)
    ap.add_argument("--ipa-out", type=Path, default=None)
    ap.add_argument("--ipa", type=Path, default=None, help="Existing IPA for --verify-only")
    ap.add_argument("--min-ios", default="15.0")
    ap.add_argument("--repack-only", action="store_true", help="Skip UAT stage; reuse/rebuild pack tree from Saved/StagedBuilds/IOS")
    ap.add_argument("--verify-only", action="store_true", help="Only run IPA assertions against --ipa")
    ap.add_argument("--no-early-zpass", action="store_true")
    ap.add_argument("--allow-metal-only", action="store_true", help="Allow builds without metal_sim shader cache (e.g. UE4 SP_METAL)")
    ap.add_argument("--extra-pack-arg", action="append", default=[])
    args = ap.parse_args()

    uproject = find_uproject(args.project_dir)
    app_name = args.app_name or uproject.stem
    target = args.target or uproject.stem
    work_dir = args.work_dir or Path(r"D:\XCodeCross\.ultragamestudio\temp\stage_pack") / app_name
    work_dir.mkdir(parents=True, exist_ok=True)
    pack_root = work_dir / "pack_tree"
    pack_out = work_dir / "pack_out"
    ipa_out = args.ipa_out or (args.project_dir / f"{app_name}-iphonesimulator.ipa")

    if args.verify_only:
        ipa_p = args.ipa or ipa_out
        info = verify_ipa(ipa_p, app_name, uproject, args.no_early_zpass, args.allow_metal_only)
        print(json.dumps({"verify": "PASS", "ipa": str(ipa_p), **info}, indent=2, ensure_ascii=False))
        return 0

    if not args.bundle_id or not args.app_name:
        if not args.bundle_id:
            raise SystemExit("--bundle-id is required for Stage/Pack")
    if not args.repack_only:
        uat_stage = run_uat_stage(args.engine_dir, uproject, target, args.client_config, args.client_architecture, work_dir / "uat_stage.log")
    else:
        uat_stage = args.project_dir / "Saved" / "StagedBuilds" / "IOS"
        if not uat_stage.is_dir():
            raise SystemExit(f"--repack-only requires existing {uat_stage}")

    prepare_pack_root(args.project_dir, uproject, target, uat_stage, pack_root, args.no_early_zpass, args.allow_metal_only)

    binary = args.binary or (args.project_dir / "Binaries" / "IOS" / target)
    if not binary.is_file():
        alt = args.project_dir / "Binaries" / "IOS" / f"{uproject.stem}"
        if alt.is_file():
            binary = alt
        else:
            candidates = [p for p in (args.project_dir / "Binaries" / "IOS").glob("*") if p.is_file() and not p.suffix] if (args.project_dir / "Binaries" / "IOS").is_dir() else []
            raise SystemExit(f"Binary not found at {binary}; candidates in Binaries/IOS: {[p.name for p in candidates]}")

    pack_script = XCROSS_ROOT / "tools" / "xcross-pack" / "xcross_pack.py"
    cmd = [
        sys.executable, str(pack_script),
        "--binary", str(binary),
        "--app-name", app_name,
        "--bundle-id", args.bundle_id,
        "--out-dir", str(pack_out),
        "--ipa-out", str(ipa_out),
        "--min-ios", str(args.min_ios),
        "--platform", "iphonesimulator",
        "--sdk-dir", str(XCROSS_ROOT / "sdks" / "iPhoneSimulator.sdk"),
        "--template-dir", str(XCROSS_ROOT / "templates" / "ios-minimal"),
        "--resource", str(pack_root / "cookeddata"),
        "--resource", str(pack_root / "uecommandline.txt"),
        "--adhoc",
    ]
    mute = pack_root / "mute.caf"
    if mute.is_file():
        cmd.extend(["--resource", str(mute)])
    cmd.extend(args.extra_pack_arg)
    print("[pack] Running xcross_pack.py ...")
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        print(p.stdout.decode("utf-8", errors="replace")[-3000:])
        print(p.stderr.decode("utf-8", errors="replace")[-3000:], file=sys.stderr)
        return p.returncode or 1

    info = verify_ipa(ipa_out, app_name, uproject, args.no_early_zpass, args.allow_metal_only)
    print(json.dumps({"pack_and_verify": "PASS", "ipa": str(ipa_out), **info}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
