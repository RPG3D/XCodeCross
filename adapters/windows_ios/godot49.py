"""Godot 4.9 .NET: compile the managed assembly and link an arm64 iOS template."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

from common import ROOT, environment, linker, require, verify_image

SYSTEM_LIBS = ["System.Native", "System.IO.Compression.Native", "System.Globalization.Native",
               "System.Net.Security.Native", "System.Security.Cryptography.Native.Apple"]
FRAMEWORKS = """UIKit Foundation QuartzCore CoreGraphics CoreText AVFoundation AudioToolbox
CoreAudio CoreMotion CoreMedia CoreVideo Metal MetalKit Security SystemConfiguration GameController
CoreHaptics CoreServices CoreFoundation AVFAudio UniformTypeIdentifiers CoreImage ImageIO Accelerate
GameKit StoreKit Network CoreBluetooth CoreLocation IOSurface WebKit VideoToolbox CoreMIDI CoreML
MetalFX ModelIO CoreAudioKit CoreTelephony""".split()


def frameworks(names):
    return [arg for name in names for arg in ("-framework", name)]


def compile_aot(assembly, rdxml, cache, output, env, flags):
    ilc = cache / "runtime.win-x64.microsoft.dotnet.ilcompiler/10.0.15/tools/ilc.exe"
    runtime = cache / "microsoft.netcore.app.runtime.nativeaot.ios-arm64/10.0.15/runtimes/ios-arm64"
    native = runtime / "native"
    require(ilc, native / "System.Private.CoreLib.dll", assembly.parent / "GodotSharp.dll")
    libraries = ["Runtime.WorkstationGC", "standalonegc-disabled", "eventpipe-disabled", "aotminipal",
                 "stdc++compat", *SYSTEM_LIBS, "brotlidec", "brotlienc", "brotlicommon"]
    inputs = [native / "libbootstrapperdll.o", *(native / f"lib{n}.a" for n in libraries)]
    require(*inputs)
    obj = output / (assembly.stem + ".o")
    dylib = assembly.stem + ".dylib"
    params = [str(assembly), f"-o:{obj}", "--nativelib", "--targetos:ios", "--targetarch:arm64",
              f"--exportsfile:{output / 'exports.txt'}", "--root:GodotSharp", "--root:"+assembly.stem]
    if rdxml:
        params.append("--rdxml:"+str(rdxml.resolve(strict=True)))
    for name in ("CoreLib", "StackTraceMetadata", "TypeLoader", "Reflection.Execution"):
        params.append("--initassembly:System.Private."+name)
    params.extend(Path(__file__).with_name("godot49-ilc.txt").read_text().splitlines())
    for folder in (runtime / "lib/net10.0", native, assembly.parent):
        params.extend("-r:"+str(f) for f in sorted(folder.glob("*.dll")) if f != assembly)
    params.extend("--directpinvoke:"+n for n in SYSTEM_LIBS)
    rsp = output / "ilc.rsp"
    rsp.write_text("\n".join(params)+"\n", encoding="utf-8")
    subprocess.run([ilc, "@ilc.rsp"], cwd=output, env=env, check=True)
    exports = (output / "exports.txt").read_text()
    if "_godotsharp_game_main_init" not in exports:
        raise ValueError("Missing Godot native entry point. Check Godot source generators.")
    subprocess.run([*flags, "-dynamiclib", f"-Wl,-install_name,@rpath/{dylib}",
                    "-Wl,-exported_symbols_list,exports.txt", obj, *inputs,
                    *frameworks(["CoreFoundation", "Foundation", "Security", "SystemConfiguration", "Network", "GSS"]),
                    "-lz", "-licucore", "-lc++", "-o", dylib], cwd=output, env=env, check=True)
    verify_image(env, output / dylib, "DYLIB")
    exported = subprocess.check_output([Path(env["XCROSS_LLVM_BIN"]) / "llvm-objdump.exe",
                                        "--macho", "--exports-trie", output / dylib], text=True)
    if "_godotsharp_game_main_init" not in exported:
        raise ValueError("LLD did not export the Godot entry point")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assembly", type=Path, required=True, help="ExportRelease DLL, adjacent dependencies")
    parser.add_argument("--template", type=Path, required=True, help="Device libgodot.a with .NET enabled")
    parser.add_argument("--rdxml", type=Path)
    parser.add_argument("--plugins", type=Path, help="Generated plugin startup .cpp, default: no native plugins")
    parser.add_argument("--profile")
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    parser.add_argument("--nuget", type=Path, default=Path(os.getenv("NUGET_PACKAGES", Path.home()/".nuget/packages")))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--swift-lib", type=Path, help="Matching iPhoneOS Swift libraries directory")
    group.add_argument("--probe-anchor", action="store_true", help="Link-only experiment, not for deployment")
    args = parser.parse_args()
    env = environment(args.profile)
    ld = linker(env)
    assembly = args.assembly.resolve(strict=True)
    template = args.template.resolve(strict=True)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    common = ["--target=arm64-apple-ios15.0"]
    flags = [ROOT / "bin/xcross-ld.exe", *common, "--ld-path="+ld.as_posix(), "-Wl,-dead_strip"]
    sdk = Path(env["XCROSS_IOS_SDK"])
    cc = [Path(env["XCROSS_LLVM_BIN"]) / "clang.exe", *common, "-isysroot", sdk, "-c"]
    plugins = args.plugins or Path(__file__).with_name("godot49-plugins.cpp")
    subprocess.run([*cc, plugins.resolve(strict=True), "-o", "plugins.o"], cwd=output, env=env, check=True)
    extra = []
    if args.probe_anchor:
        print("WARNING: link-only Swift 5.6 anchor, not a deployable build", file=sys.stderr)
        anchor = Path(__file__).with_name("SwiftLinkAnchor.c")
        subprocess.run([*cc, anchor, "-o", "SwiftLinkAnchor.o"], cwd=output, env=env, check=True)
        extra.append("SwiftLinkAnchor.o")
    elif args.swift_lib:
        extra += ["-L"+args.swift_lib.resolve(strict=True).as_posix(), "-lswiftCompatibility56"]
    subprocess.run([*flags, "-ObjC", "-L"+(sdk/"usr/lib/swift").as_posix(),
                    "-Wl,-rpath,@executable_path/Frameworks", "plugins.o", template, *extra,
                    "-lz", "-liconv", "-lsqlite3", "-lresolv", "-lc++", "-lc++abi", "-lbz2",
                    *frameworks(FRAMEWORKS), "-o", "GodotGame"], cwd=output, env=env, check=True)
    verify_image(env, output / "GodotGame", "EXECUTE")
    compile_aot(assembly, args.rdxml, args.nuget.resolve(), output, env, flags)


if __name__ == "__main__":
    main()
