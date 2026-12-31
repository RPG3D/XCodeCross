"""Inputs shared by the standalone Windows iOS experiments."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from xcross_core.profile import load_profile


def require(*files):
    for file in files:
        if not file.is_file():
            raise FileNotFoundError(file)


def environment(profile=None):
    selected = load_profile(profile, xcross_root=ROOT)
    sdk = selected.sdk_for("iphoneos").path
    require(sdk / "SDKSettings.json", sdk / "usr/lib/libSystem.tbd", selected.rt_lib_path("iphoneos"))
    ndk = Path(os.environ.get("ANDROID_HOME", Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk"))
    default = ndk / "ndk/29.0.14206865/toolchains/llvm/prebuilt/windows-x86_64/bin"
    llvm = Path(os.environ.get("XCROSS_LLVM_BIN", default)).resolve()
    require(llvm / "clang.exe", llvm / "llvm-objdump.exe")
    env = dict(os.environ, XCROSS_ROOT=str(ROOT), XCROSS_LLVM_BIN=str(llvm),
               XCROSS_IOS_SDK=str(sdk), XCROSS_DARWIN_RT=str(selected.darwin_rt_dir))
    if selected.source:
        env["XCROSS_PROFILE"] = str(selected.source)
    return env


def linker(env):
    llvm = Path(env["XCROSS_LLVM_BIN"])
    ld = llvm / "ld64.lld.exe"
    if not ld.exists():
        ld = Path.home() / ".rustup/toolchains/stable-x86_64-pc-windows-msvc/lib/rustlib/x86_64-pc-windows-msvc/bin/gcc-ld/ld64.lld.exe"
    ld = Path(env.get("XCROSS_LD64", ld)).resolve()
    require(ld, llvm / "clang++.exe", ROOT / "bin/xcross-ld.exe")
    env["XCROSS_LD64"] = str(ld)
    return ld


def verify_image(env, image, kind):
    require(image)
    tool = Path(env["XCROSS_LLVM_BIN"]) / "llvm-objdump.exe"
    headers = subprocess.check_output([tool, "--macho", "--private-headers", image], text=True)
    lines = [line.strip() for line in headers.splitlines()]
    if not any("ARM64" in line and kind in line.split() for line in lines) or "platform ios" not in lines:
        raise ValueError(f"Expected iOS device ARM64 {kind}: {image}")
    if kind == "EXECUTE" and "cmd LC_MAIN" not in lines:
        raise ValueError(f"Missing LC_MAIN in {image}")
    print(f"{kind}: {image} ({image.stat().st_size:,} bytes)", flush=True)
