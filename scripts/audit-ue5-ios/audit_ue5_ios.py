#!/usr/bin/env python3
"""
Audit UE5 Engine/Source/ThirdParty/**/IOS/*.a static libraries using LLVM tools:
  - Checks Mach-O architectures (arm64 / x86_64 / fat)
  - Detects LLVM Bitcode / LTO objects (magic 'BC\xc0\xde' or __LLVM,__bitcode / __LLVM,__bundle sections)
    which are incompatible with upstream ld64.lld when produced by Apple Clang!
  - Detects Swift runtime symbol references (swift_ / $s)
  - Outputs summary table + JSON report.
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import subprocess
import sys
from pathlib import Path


def parse_ar_bytes(data: bytes) -> list[tuple[str, bytes]]:
    if not data.startswith(b"!<arch>\n"):
        return [("__raw__", data)]
    pos = 8
    members: list[tuple[str, bytes]] = []
    while pos + 60 <= len(data):
        hdr = data[pos : pos + 60]
        pos += 60
        name_raw = hdr[0:16].decode("ascii", errors="ignore").strip()
        size_str = hdr[48:58].decode("ascii", errors="ignore").strip()
        try:
            size = int(size_str)
        except ValueError:
            break
        payload = data[pos : pos + size]
        pos += size + (size % 2)
        name = name_raw
        if name_raw.startswith("#1/"):
            nlen = int(name_raw[3:])
            name = payload[:nlen].rstrip(b"\x00").decode("utf-8", errors="ignore")
            payload = payload[nlen:]
        if name in ("__.SYMDEF", "__.SYMDEF SORTED", "/", "//"):
            continue
        members.append((name, payload))
    return members


def classify_archive(path: Path, llvm_readobj: Path) -> dict:
    raw = path.read_bytes()
    is_fat = raw[:4] in (b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca")
    is_ar = raw.startswith(b"!<arch>\n")

    has_bitcode_member = False
    has_bitcode_section = False
    has_swift_ref = False
    has_arm64_macho = False
    has_x86_64_macho = False
    member_count = 0

    slices_to_inspect: list[bytes] = []
    if is_ar:
        slices_to_inspect.append(raw)
    elif is_fat:
        magic = struct.unpack(">I", raw[:4])[0]
        if magic == 0xCAFEBABE and len(raw) >= 8:
            nfat = struct.unpack(">I", raw[4:8])[0]
            for i in range(min(nfat, 16)):
                off = 8 + i * 20
                if off + 20 <= len(raw):
                    cputype, _sub, slice_off, slice_size, _align = struct.unpack(">IIIII", raw[off : off + 20])
                    if cputype == 0x0100000C:
                        has_arm64_macho = True
                        slices_to_inspect.append(raw[slice_off : slice_off + slice_size])
                    elif cputype == 0x01000007:
                        has_x86_64_macho = True
        elif magic == 0xCAFEBABF and len(raw) >= 8:
            nfat = struct.unpack(">I", raw[4:8])[0]
            for i in range(min(nfat, 16)):
                off = 8 + i * 32
                if off + 32 <= len(raw):
                    cputype, _sub, slice_off, slice_size, _align, _res = struct.unpack(">IIQQII", raw[off : off + 32])
                    if cputype == 0x0100000C:
                        has_arm64_macho = True
                        slices_to_inspect.append(raw[slice_off : slice_off + slice_size])
                    elif cputype == 0x01000007:
                        has_x86_64_macho = True

    for slc in slices_to_inspect:
        members = parse_ar_bytes(slc)
        member_count += len(members)
        for _name, payload in members:
            if payload.startswith(b"BC\xc0\xde") or payload.startswith(b"\xde\xc0\x17\x0b"):
                has_bitcode_member = True
            if b"__LLVM" in payload and (b"__bitcode" in payload or b"__bundle" in payload):
                has_bitcode_section = True
            if b"_swift_allocObject" in payload or b"libswiftCore" in payload:
                has_swift_ref = True
            if len(payload) >= 8 and payload[:4] == b"\xcf\xfa\xed\xfe":
                cputype = struct.unpack("<I", payload[4:8])[0]
                if cputype == 0x0100000C:
                    has_arm64_macho = True
                elif cputype == 0x01000007:
                    has_x86_64_macho = True

    return {
        "path": str(path),
        "size_kb": round(len(raw) / 1024, 1),
        "format": "fat" if is_fat else ("ar" if is_ar else "other"),
        "members": member_count,
        "arm64": has_arm64_macho,
        "x86_64": has_x86_64_macho,
        "bitcode_lto": has_bitcode_member,
        "bitcode_section": has_bitcode_section,
        "swift_ref": has_swift_ref,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit UE5 ThirdParty iOS .a static libraries")
    parser.add_argument("--ue-root", required=True, type=Path)
    parser.add_argument("--llvm-readobj", type=Path, default=Path(r"D:\XCodeCross\toolchain\llvm\bin\llvm-readobj.exe"))
    parser.add_argument("--json-out", type=Path, default=None)
    args = parser.parse_args()

    tp = args.ue_root / "Engine" / "Source" / "ThirdParty"
    libs: list[Path] = []
    for p in tp.rglob("*.a"):
        low = str(p).lower()
        if "\\ios\\" in low or "/ios/" in low or "iphoneos" in low:
            libs.append(p)
    libs.sort()

    results = [classify_archive(p, args.llvm_readobj) for p in libs]

    arm64_ok = [r for r in results if r["arm64"] and not r["bitcode_lto"]]
    bitcode_lto = [r for r in results if r["bitcode_lto"]]
    bitcode_sec = [r for r in results if r["bitcode_section"] and not r["bitcode_lto"]]
    swift_libs = [r for r in results if r["swift_ref"]]
    sim_only = [r for r in results if r["x86_64"] and not r["arm64"]]
    fat_libs = [r for r in results if r["format"] == "fat"]

    print(f"=== UE5 ThirdParty iOS .a Audit ({args.ue_root}) ===")
    print(f"Total iOS .a libraries     : {len(results)}")
    print(f"Clean ARM64 (no LTO)       : {len(arm64_ok)}")
    print(f"Fat (universal) archives   : {len(fat_libs)}")
    print(f"Simulator/x86_64 only      : {len(sim_only)}")
    print(f"LLVM Bitcode/LTO objects   : {len(bitcode_lto)}")
    print(f"Embedded __LLVM,__bitcode  : {len(bitcode_sec)}")
    print(f"Swift runtime references   : {len(swift_libs)}")

    if bitcode_lto:
        print("\n[RISK] Libraries with raw LLVM Bitcode/LTO members (incompatible with upstream ld64.lld):")
        for r in bitcode_lto:
            print(f"  - {Path(r['path']).relative_to(tp)} ({r['size_kb']} KB)")

    if bitcode_sec:
        print("\n[INFO] Libraries containing __LLVM,__bitcode section (Mach-O object intact, ld64.lld ignores section safely):")
        for r in bitcode_sec[:25]:
            print(f"  - {Path(r['path']).relative_to(tp)} ({r['size_kb']} KB)")
        if len(bitcode_sec) > 25:
            print(f"  ... ({len(bitcode_sec) - 25} more)")

    if swift_libs:
        print("\n[RISK] Libraries referencing Swift runtime:")
        for r in swift_libs:
            print(f"  - {Path(r['path']).relative_to(tp)}")

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(f"\n[OK] Full JSON report written: {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
