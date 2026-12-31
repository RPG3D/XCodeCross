"""Probe the Unity 7 Windows IL2CPP host against iOS assemblies. No Player link or IPA."""
import argparse
import concurrent.futures
import json
from pathlib import Path
import shutil
import struct
import subprocess

from common import environment, require, verify_image


def strip(ios, managed, xml, main, work):
    # In the tested macOS support package the arm64 UnityLinker is managed,
    # but il2cpp itself is a Mach-O executable. Use the Windows converter below.
    deploy = ios / "il2cpp/build/deploy_arm64"
    host = work / "linker-host"
    host.mkdir()
    require(deploy / "UnityLinker.dll", ios / "modules.asset", managed / main)
    for dll in deploy.glob("*.dll"):
        if not dll.name.startswith(("System.", "mscorlib", "netstandard", "Microsoft.Win32",
                                    "Microsoft.CSharp", "Microsoft.VisualBasic")):
            shutil.copyfile(dll, host / dll.name)
    runtime = {"tfm": "net10.0", "framework": {"name": "Microsoft.NETCore.App", "version": "10.0.0"},
               "configProperties": {"System.Globalization.Invariant": True}}
    (host / "UnityLinker.runtimeconfig.json").write_text(json.dumps({"runtimeOptions": runtime}))
    dest = work / "Stripped"
    flags = [f'--reference="{f}"' for f in sorted(managed.glob("*.dll"))]
    flags.extend([f'--out="{dest}"', f'--include-assembly="{managed / main}"',
                  "--dotnetruntime=Il2Cpp", "--architecture=Arm64", "--platform=iOS",
                  f'--engine-modules-asset-file="{ios / "modules.asset"}"'])
    if xml:
        flags.append(f'--include-link-xml="{xml.resolve(strict=True)}"')
    (work / "linker.rsp").write_text("\n".join(flags)+"\n", encoding="utf-8")
    subprocess.run(["dotnet", host / "UnityLinker.dll", "@linker.rsp"], cwd=work, check=True)
    return dest


def convert(data, stripped, work):
    converter = data / "il2cpp/build/deploy/il2cpp.exe"
    symbols = data / "Tools/usymtool.exe"
    require(converter, symbols)
    sources = work / "Cpp7"
    assemblies = sorted(stripped.glob("*.dll"))
    if not assemblies:
        raise ValueError("No IL2CPP input assemblies")
    flags = ["--convert-to-cpp", *(f'--assembly="{f}"' for f in assemblies),
             f'--generatedcppdir="{sources}"', f'--data-folder="{work / "Data7"}"',
             f'--symbols-folder="{sources / "Symbols"}"', "--emit-null-checks",
             "--enable-array-bounds-check", "--static-lib-il2-cpp", f'--usymtool-path="{symbols}"']
    (work / "convert.rsp").write_text("\n".join(flags)+"\n", encoding="utf-8")
    subprocess.run([converter, "@convert.rsp"], cwd=work, check=True)
    with (work / "Data7/Metadata/global-metadata.dat").open("rb") as stream:
        magic, version = struct.unpack("<II", stream.read(8))
    if magic != 0xFAB11BAF:
        raise ValueError("Invalid global-metadata.dat")
    print(f"{len(assemblies)} assemblies, metadata version {version}", flush=True)
    return sources


def compile_sample(data, sources, patterns, jobs, env):
    il = data / "il2cpp"
    out = sources.parent / "Objects"
    out.mkdir()
    cc = Path(env["XCROSS_LLVM_BIN"]) / "clang.exe"
    flags = ["--target=arm64-apple-ios16.0", "-isysroot", env["XCROSS_IOS_SDK"],
             "-std=gnu++17", "-stdlib=libc++", "-fvisibility=hidden", "-fwrapv",
             "-fno-strict-aliasing", "-ffunction-sections", "-fdata-sections", "-O0"]
    defines = """BASELIB_INLINE_NAMESPACE=il2cpp_baselib MONO_NET_BCL=1 RUNTIME_IL2CPP=1
        IL2CPP_MONO_DEBUGGER_DISABLED IL2CPP_MONO_DEBUGGER=0 IL2CPP_ENABLE_WRITE_BARRIERS=1
        IL2CPP_INCREMENTAL_TIME_SLICE=3 GC_INCREMENTAL=1 GC_THREADS=1 GC_DARWIN_THREADS=1
        IL2CPP_GC_BOEHM=1 HAVE_BDWGC_GC HAVE_BOEHM_GC UNITY_VERSION_VER=7000
        UNITY_VERSION_MAJ=0 UNITY_VERSION_MIN=0 UNITY_IOS=1 UNITY_IPHONE=1 NDEBUG=1
        NET_4_0=1 ENABLE_IL2CPP=1 IL2CPP_ENABLE_COM=0"""
    flags.extend("-D"+s for s in defines.split())
    for directory in ("libil2cpp", "libil2cpp/pch", ".", "external", "external/baselib/Include",
                      "external/baselib/Platforms/IOS/Include", "external/bdwgc/include",
                      "external/bdwgc/libatomic_ops/src", "external/runtime/src/native"):
        flags.append("-I"+str(il/directory))
    flags.append("-I"+str(sources))
    files = {sources/"Il2CppCodeRegistration.cpp", sources/"Il2CppMetadataRegistration.cpp"}
    for pattern in patterns or ["Assembly-CSharp*.cpp"]:
        matched = [f for f in sources.glob("*.cpp") if f.match(pattern)]
        if not matched:
            raise ValueError(f"No generated C++ matches {pattern}")
        files.update(matched)
    require(*files)

    def compile_one(source):
        obj = out/(source.name+".o")
        subprocess.run([cc, *flags, "-c", source, "-o", obj], cwd=out, check=True)
        verify_image(env, obj, "OBJECT")

    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        list(pool.map(compile_one, sorted(files)))
    print(f"Verified {len(files)} arm64 iOS objects. No Unity 7 Player was linked.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--editor", type=Path, required=True, help="Windows Unity 7 Editor directory")
    p.add_argument("--output", type=Path, required=True, help="New output directory")
    p.add_argument("--profile")
    inputs = p.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--stripped", type=Path, help="Existing iOS IL2CPP linker output")
    inputs.add_argument("--managed", type=Path, help="Input DLL directory for the Mac arm64 UnityLinker probe")
    p.add_argument("--ios-support", type=Path, help="Extracted iOSSupport for --managed")
    p.add_argument("--link-xml", type=Path)
    p.add_argument("--main", default="Assembly-CSharp.dll")
    p.add_argument("--source", action="append", help="Generated .cpp filename or glob, repeatable")
    p.add_argument("--jobs", type=int, default=8)
    args = p.parse_args()
    if args.managed and not args.ios_support:
        p.error("--managed needs --ios-support")
    env = environment(args.profile)
    data = args.editor.resolve(strict=True) / "Data"
    work = args.output.resolve()
    work.mkdir(parents=True, exist_ok=False)
    if args.managed:
        stripped = strip(args.ios_support.resolve(), args.managed.resolve(), args.link_xml, args.main, work)
    else:
        stripped = args.stripped.resolve(strict=True)
    sources = convert(data, stripped, work)
    compile_sample(data, sources, args.source, args.jobs, env)


if __name__ == "__main__":
    main()
