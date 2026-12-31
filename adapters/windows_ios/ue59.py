"""Build a local UE 5.9 installed-engine UBT and optionally an iOS Game target."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import zipfile

from common import ROOT, environment, linker, require
from ue59_patch import overrides
from verify_ue import verify_game

HERE = Path(__file__).resolve().parent
WORK = ROOT / "out/ue59-local"
DLL = WORK / "UBT/UnrealBuildTool.dll"


def build_ubt(engine, sdk_version, ref_version):
    ubt = engine / "Source/Programs/UnrealBuildTool"
    dist = engine / "Binaries/DotNET/UnrealBuildTool"
    dotnet = Path(shutil.which("dotnet") or "dotnet").resolve()
    csc = dotnet.parent / "sdk" / sdk_version / "Roslyn/bincore/csc.dll"
    pack = dotnet.parent / "packs/Microsoft.NETCore.App.Ref" / ref_version
    require(csc, pack / "ref/net10.0/System.Runtime.dll", dist / "UnrealBuildTool.dll")
    generated = overrides(ubt, WORK / "generated")
    refs = {f.name.lower(): f for d in [dist, pack / "ref/net10.0"]
            for f in d.glob("*.dll") if f.name != "UnrealBuildTool.dll"}
    files = [generated.get(f, f) for f in ubt.rglob("*.cs")
             if not {"bin", "obj"}.intersection(f.relative_to(ubt).parts)]
    files.extend(engine.glob("Platforms/*/Source/Programs/UnrealBuildTool/**/*.cs"))
    files += [WORK / "generated/WindowsCrossIOSToolChain.cs", HERE / "LocalIOSPlatformSDK.cs"]
    rsp = WORK / "ubt.rsp"
    args = ["-nologo", "-langversion:preview", "-target:exe", '-out:"UBT/UnrealBuildTool.dll"',
            "-unsafe", "-nullable:enable", "-define:NET10_0,NET10_0_OR_GREATER"]
    args.extend(f'-r:"{f}"' for f in sorted(refs.values()))
    args.extend(f'-analyzer:"{f}"' for f in sorted((pack / "analyzers/dotnet/cs").glob("System*.dll")))
    args.extend(f'"{f}"' for f in sorted(files))
    rsp.write_text("\n".join(args)+"\n", encoding="utf-8")
    # Exclude the installed apphost and UBT itself. Write only into this checkout's ignored out/.
    shutil.copytree(dist, DLL.parent, dirs_exist_ok=True, copy_function=shutil.copyfile,
                    ignore=shutil.ignore_patterns("UnrealBuildTool.dll","UnrealBuildTool.exe","UnrealBuildTool.pdb"))
    subprocess.run([dotnet, csc, "@ubt.rsp"], cwd=WORK, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, required=True, help="UE install root containing Engine/")
    parser.add_argument("--project", type=Path, help="Omit to just generate and compile UBT")
    parser.add_argument("--target", help="Defaults to the project stem")
    parser.add_argument("--verify-mono", action="store_true", help="Require UnrealSharp Mono and CoreLib symbols")
    parser.add_argument("--profile")
    parser.add_argument("--dotnet-sdk", default="10.0.302")
    parser.add_argument("--ref-pack", default="10.0.16")
    parser.add_argument("--rebuild-tool", action="store_true")
    parser.add_argument("--force-headers", action="store_true")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    engine = args.engine.resolve() / "Engine"
    version = json.loads((engine / "Build/Build.version").read_text(encoding="utf-8-sig"))
    if (version["MajorVersion"], version["MinorVersion"], version["Changelist"]) != (5, 9, 61469031):
        parser.error("Only Launcher UE 5.9 CL 61469031 was tested. Review markers before porting.")
    local_sources = [HERE / f for f in ("ue59.py", "ue59_patch.py", "LocalIOSPlatformSDK.cs")]
    local_sources.append(ROOT / "ue5-patch/UBT/WindowsCrossIOSToolChain.cs")
    if (not args.project or not DLL.is_file() or args.rebuild_tool or
            any(f.stat().st_mtime_ns > DLL.stat().st_mtime_ns for f in local_sources)):
        build_ubt(engine, args.dotnet_sdk, args.ref_pack)
    if not args.project:
        print(DLL)
        return
    project = args.project.resolve(strict=True)
    target = args.target or project.stem
    env = environment(args.profile)
    linker(env)
    require(ROOT / "bin/xcross-cxx.exe", ROOT / "bin/xcross-libtool.exe",
            engine / "Binaries/IOS/UnrealGame.target")
    marketplace = engine / "Source/Runtime/IOS/MarketplaceKit/MarketplaceKitWrapper.embeddedframework.zip"
    framework = WORK / "Frameworks/MarketplaceKitWrapper.embeddedframework"
    with zipfile.ZipFile(marketplace) as archive:
        archive.extractall(framework.parent)
    require(framework / "MarketplaceKitWrapper.framework/MarketplaceKitWrapper")
    env.update(XCROSS_LOCAL_IOS="1", XCROSS_UE_ROOT=str(engine.parent),
               XCROSS_MARKETPLACE_DIR=str(framework))
    cmd = ["dotnet", DLL, target, "IOS", "Development", f"-Project={project}",
           f"-RootDirectory={engine.parent}", "-architecture=arm64", "-NoUBA", "-NoHotReload",
           "-NoUBTMakefiles", "-SkipDeploy", f"-MaxParallelActions={args.jobs}",
           f"-Log={WORK / 'ios-development.log'}"]
    if args.force_headers:
        cmd.append("-ForceHeaderGeneration")
    subprocess.run(cmd, cwd=WORK, env=env, check=True)
    output = project.parent / "Binaries/IOS" / target
    verify_game(env, output, args.verify_mono)


if __name__ == "__main__":
    main()
