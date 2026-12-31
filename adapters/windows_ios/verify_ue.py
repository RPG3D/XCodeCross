"""Validate a Development Game receipt and its device image, optionally with Mono."""
import argparse
import json
from pathlib import Path
import subprocess

from common import verify_image


def verify_game(env, image, mono=False):
    receipt = json.loads(image.with_name(image.name + ".target").read_text(encoding="utf-8-sig"))
    expected = {"TargetName": image.name, "TargetType": "Game", "Architecture": "arm64",
                "Configuration": "Development", "Platform": "IOS"}
    for key, value in expected.items():
        if receipt.get(key) != value:
            raise ValueError(f"Expected {key}={value}, got {receipt.get(key)}")
    verify_image(env, image, "EXECUTE")
    if not mono:
        return
    nm = Path(env["XCROSS_LLVM_BIN"]) / "llvm-nm.exe"
    needed = {b"_main", b"_mono_jit_init_version", b"_mono_aot_module_System_Private_CoreLib_info"}
    with subprocess.Popen([nm, "-m", image], stdout=subprocess.PIPE) as proc:
        for line in proc.stdout:
            if b"dynamically looked up" in line:
                raise ValueError(f"Unexpected dynamic lookup: {line!r}")
            if b"(undefined)" not in line and line.strip():
                needed.discard(line.split()[-1])
        if proc.wait() or needed:
            raise ValueError(f"Unable to confirm native Mono symbols: {needed}")
    print("Mono and AOT CoreLib verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("llvm_bin", type=Path)
    parser.add_argument("image", type=Path)
    parser.add_argument("--mono", action="store_true")
    opts = parser.parse_args()
    verify_game({"XCROSS_LLVM_BIN": opts.llvm_bin}, opts.image, opts.mono)
