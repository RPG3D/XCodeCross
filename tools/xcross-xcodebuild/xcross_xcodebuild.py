#!/usr/bin/env python3
"""
XCodeCross Universal Native Windows `xcodebuild` Driver (`xcross-xcodebuild`)

Engine-agnostic Xcode build & delivery driver for Windows:
  - Parses ANY .xcworkspace / .xcodeproj/project.pbxproj via OpenStep AST + .xcconfig
    (supporting PBXNativeTarget, multi-target dependencies, Xcode 16+ Synchronized Folders,
    conditional build settings, .xcframework slicing, Universal arm64+x86_64 builds).
  - Generates stable BuildPlan IR JSON + build.ninja and executes incremental parallel builds.
  - Packages & signs iOS (.app + .ipa) and macOS (.app + Hardened Runtime + .dmg + Notary).
  - Cleanly delegates UE5 PBXLegacyTarget projects to adapters/ue5/ue5_adapter.py.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_THIS_DIR = Path(__file__).resolve().parent
_TOOLS_DIR = _THIS_DIR.parent
_ROOT_DIR = _TOOLS_DIR.parent
for _p in (str(_TOOLS_DIR), str(_TOOLS_DIR / "xcross-proj"), str(_ROOT_DIR / "adapters" / "ue5")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from build_executor import execute_build_plan  # noqa: E402
from pbxproj_loader import PbxProjectGraph, resolve_project_from_workspace, resolve_scheme  # noqa: E402


def _split_xcodebuild_overrides(unknown_args: list[str]) -> tuple[dict[str, str], list[str]]:
    overrides: dict[str, str] = {}
    leftover: list[str] = []
    for tok in unknown_args:
        if "=" in tok and not tok.startswith("-"):
            k, v = tok.split("=", 1)
            k = k.strip()
            if k:
                overrides[k] = v
                continue
        leftover.append(tok)
    return overrides, leftover


def main() -> int:
    parser = argparse.ArgumentParser(
        description="XCodeCross Universal Native Windows xcodebuild Driver",
        allow_abbrev=False,
    )
    parser.add_argument("-project", "--project", type=Path, default=None, help="Path to .xcodeproj")
    parser.add_argument("-workspace", "--workspace", type=Path, default=None, help="Path to .xcworkspace")
    parser.add_argument("-scheme", "--scheme", default=None, help="Xcode scheme name")
    parser.add_argument("-target", "--target", default=None, help="Target name (overrides scheme/default)")
    parser.add_argument("-configuration", "--configuration", default="Release", help="Debug|Release|Development|Shipping")
    parser.add_argument(
        "-sdk", "--sdk",
        choices=["iphoneos", "iphonesimulator", "macosx", "macos", "ios", "iossim"],
        default=None,
        help="Target SDK (auto-inferred from project if omitted)",
    )
    parser.add_argument("-arch", "--arch", action="append", default=[], help="Target arch (repeatable, e.g. -arch arm64 -arch x86_64)")
    parser.add_argument("--profile", default=None, help="Versioned Xcode profile name/path (default: active profile)")
    parser.add_argument("--xcross-root", type=Path, default=_ROOT_DIR)
    parser.add_argument("--build-dir", type=Path, default=None, help="Intermediates & BuildPlan IR directory")
    parser.add_argument("--out-dir", type=Path, default=None, help="Packaged output directory (.app / .ipa / .dmg)")
    parser.add_argument("--ipa-out", type=Path, default=None, help="Output .ipa path (iOS)")
    parser.add_argument("--dmg-out", type=Path, default=None, help="Output .dmg path (macOS)")
    parser.add_argument("--dmg", action="store_true", help="Create macOS UDZO .dmg automatically")
    parser.add_argument("--bundle-id", default=None, help="Override PRODUCT_BUNDLE_IDENTIFIER")
    parser.add_argument("--resource", action="append", default=[], type=Path, help="Extra resources to bundle")
    parser.add_argument("--p12-file", type=Path, default=None)
    parser.add_argument("--p12-password-file", type=Path, default=None)
    parser.add_argument("--mobileprovision", type=Path, default=None)
    parser.add_argument("--adhoc", action="store_true", default=True)
    parser.add_argument("--no-sign", action="store_true")
    parser.add_argument("--hardened-runtime", action="store_true", default=None, help="Force enable macOS Hardened Runtime")
    parser.add_argument("--notarize", action="store_true", help="Notarize & staple macOS artifact via rcodesign")
    parser.add_argument("--api-key-path", type=Path, default=None)
    parser.add_argument("--jobs", "--max-jobs", dest="jobs", type=int, default=8)
    parser.add_argument("--no-pack", action="store_true", help="Compile/link only without .app/.ipa/.dmg packaging")
    parser.add_argument("--inspect-only", "--plan-only", dest="plan_only", action="store_true", help="Emit BuildPlan IR JSON and exit")
    parser.add_argument("--plan-out", type=Path, default=None, help="Write BuildPlan IR JSON to this path")
    parser.add_argument("--ue-root", type=Path, default=None, help="(UE5 Legacy Target) Unreal Engine root")
    parser.add_argument("--skip-compile", action="store_true", help="(UE5 Legacy Target) Skip UBT compile")
    parser.add_argument("-v", "--verbose", action="store_true")

    args, unknown = parser.parse_known_args()
    cli_overrides, leftover = _split_xcodebuild_overrides(unknown)
    # Ignore standard xcodebuild action verbs like 'build' or 'archive'
    non_actions = [x for x in leftover if x not in ("build", "archive", "clean")]
    if non_actions:
        print(f"[FAIL] Unrecognized arguments: {non_actions}", file=sys.stderr)
        return 2

    if args.bundle_id:
        cli_overrides["PRODUCT_BUNDLE_IDENTIFIER"] = args.bundle_id

    proj = args.project
    target_name = args.target
    config = args.configuration

    if args.workspace and not proj:
        if args.scheme:
            si = resolve_scheme(args.workspace, args.scheme)
            target_name = target_name or si.get("target")
            if si.get("project_rel"):
                cand = (args.workspace.parent / si["project_rel"]).resolve()
                if cand.exists():
                    proj = cand
        if not proj:
            proj = resolve_project_from_workspace(args.workspace, target_name)
    elif proj and args.scheme and not target_name:
        si = resolve_scheme(proj, args.scheme)
        target_name = si.get("target")

    if not proj:
        print("[FAIL] Provide -project <path.xcodeproj> or -workspace <path.xcworkspace>", file=sys.stderr)
        return 1

    graph = PbxProjectGraph(proj)
    plan = graph.generate_build_plan(
        target_name=target_name,
        configuration=config,
        sdk=args.sdk,
        archs=args.arch or None,
        profile_ref=args.profile,
        build_dir=args.build_dir,
        cli_overrides=cli_overrides,
    )

    root_target_info = next((t for t in plan["targets"] if t["name"] == plan["root_target"]), plan["targets"][-1])

    print("=== XCodeCross Universal xcodebuild (Native Windows) ===")
    print(f"  Project     : {plan['project']}")
    print(f"  Profile     : {plan['profile']['name']} (Xcode {plan['profile']['xcode_version']})")
    print(f"  Platform    : {plan['platform']} (SDK {plan['profile']['sdk_version']})")
    print(f"  Config      : {plan['configuration']}")
    print(f"  Root Target : {root_target_info['name']} (kind={root_target_info['kind']})")
    if root_target_info.get("archs"):
        print(f"  Archs       : {' '.join(root_target_info['archs'])}")
    if root_target_info.get("bundle_id"):
        print(f"  Bundle ID   : {root_target_info['bundle_id']}")

    if args.plan_out:
        args.plan_out.parent.mkdir(parents=True, exist_ok=True)
        args.plan_out.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"[OK] BuildPlan IR written: {args.plan_out}")

    if args.plan_only:
        if not args.plan_out:
            print(json.dumps(plan, indent=2, ensure_ascii=False))
        return 0

    # Route UE5 PBXLegacyTarget cleanly to adapters/ue5/
    if root_target_info.get("kind") == "legacy":
        from ue5_adapter import build_and_pack_ue5_legacy_target, detect_ue5_uproject

        uproj = detect_ue5_uproject(graph.pbxproj, root_target_info)
        if not uproj:
            print(f"[FAIL] Unsupported non-UE5 PBXLegacyTarget: {root_target_info['name']}", file=sys.stderr)
            return 1
        return build_and_pack_ue5_legacy_target(
            pbxproj=graph.pbxproj,
            legacy_target=root_target_info,
            uproject=uproj,
            configuration=config,
            sdk=plan["platform"],
            xcross_root=args.xcross_root.resolve(),
            profile_name=args.profile,
            ue_root_opt=args.ue_root,
            out_dir_opt=args.out_dir,
            ipa_out_opt=args.ipa_out,
            bundle_id_opt=args.bundle_id,
            resources=args.resource,
            p12_file=args.p12_file,
            p12_password_file=args.p12_password_file,
            mobileprovision=args.mobileprovision,
            max_jobs=args.jobs,
            skip_compile=args.skip_compile,
            no_pack=args.no_pack,
            no_sign=args.no_sign,
            force_debug_info=cli_overrides.get("GCC_GENERATE_DEBUGGING_SYMBOLS", "").upper() == "YES",
        )

    # Generic Native Xcode BuildPlan Execution
    result = execute_build_plan(
        plan=plan,
        xcross_root=args.xcross_root.resolve(),
        jobs=args.jobs,
        pack_app=not args.no_pack,
        out_dir=args.out_dir,
        ipa_out=args.ipa_out,
        dmg_out=args.dmg_out,
        make_dmg=args.dmg or (args.dmg_out is not None),
        hardened_runtime=args.hardened_runtime,
        p12_file=args.p12_file,
        p12_password_file=args.p12_password_file,
        mobileprovision=args.mobileprovision,
        adhoc=args.adhoc,
        no_sign=args.no_sign,
        notarize=args.notarize,
        api_key_path=args.api_key_path,
        extra_resources=args.resource,
        verbose=args.verbose,
    )
    print(f"[DONE] Build finished in {result['elapsed_sec']}s -> build.ninja={result['build_ninja']}")
    print(json.dumps(result["targets"], indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
