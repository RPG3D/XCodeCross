#!/usr/bin/env python3
"""
Remove stray test/demo executables (members defining `_main`) that Epic's prebuilt
iOS Simulator static archives accidentally contain (libpng152.a, libharfbuzz.a,
libOpus.sim.a). Only removes members whose non-_main symbols are not referenced
by any remaining member of the same slice, so lib closure is provably preserved.
"""

from __future__ import annotations

import argparse
import os
import shutil
import struct
import subprocess
from pathlib import Path

ARCHIVES_REL = [
    "Engine/Source/ThirdParty/libPNG/libPNG-1.5.2/lib/IOS/Simulator/libpng152.a",
    "Engine/Source/ThirdParty/HarfBuzz/harfbuzz-2.4.0/lib/IOS/Simulator/libharfbuzz.a",
    "Engine/Source/ThirdParty/libOpus/opus-1.1/IOS/libOpus.sim.a",
]


def _find_tool(xcross_root: Path, name: str) -> str:
    cand = xcross_root / "toolchain" / "llvm" / "bin" / f"{name}.exe"
    if cand.exists():
        return str(cand)
    return name


def _extract_arm64(slice_bytes: bytes, tag: str, tmp: Path, llvm_ar: str) -> tuple[bytes, list[str]]:
    d = tmp / f"{tag}_in"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    a = d / "in.a"
    a.write_bytes(slice_bytes)
    members = subprocess.run([llvm_ar, "t", str(a)], capture_output=True, text=True, check=True).stdout.splitlines()
    subprocess.run([llvm_ar, "x", str(a)], cwd=d, check=True)
    return slice_bytes, members


def _member_symbols(obj_path: Path, defined: bool, llvm_nm: str) -> set[str]:
    cmd = [llvm_nm, "--defined-only", str(obj_path)] if defined else [llvm_nm, "-u", str(obj_path)]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    syms: set[str] = set()
    for line in out.splitlines():
        s = line.strip()
        if not s or s.startswith("("):
            continue
        parts = s.split()
        if defined:
            if len(parts) >= 2 and parts[-2].upper() != "U":
                syms.add(parts[-1])
        else:
            syms.add(parts[-1])
    return syms


def _clean_slice(slice_bytes: bytes, tag: str, tmp: Path, llvm_ar: str, llvm_nm: str) -> bytes | None:
    d = tmp / f"{tag}_work"
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    in_a = d / "in.a"
    in_a.write_bytes(slice_bytes)
    orig_members = subprocess.run([llvm_ar, "t", str(in_a)], capture_output=True, text=True, check=True).stdout.splitlines()
    subprocess.run([llvm_ar, "x", str(in_a)], cwd=d, check=True)

    files = {m: d / m for m in orig_members}
    defs = {m: _member_symbols(p, True, llvm_nm) for m, p in files.items()}
    cands = [m for m in orig_members if "_main" in defs[m]]
    if not cands:
        return None

    rem = [m for m in orig_members if m not in cands]
    rem_undefs: set[str] = set()
    for m in rem:
        rem_undefs |= _member_symbols(files[m], False, llvm_nm)
    cand_non_main = set().union(*(defs[m] for m in cands)) - {"_main"}
    needed = rem_undefs & cand_non_main
    if needed:
        print(f"  [WARN] {tag}: skipping removal, remaining objects need {sorted(needed)[:5]}")
        return None

    out_a = d / "clean.a"
    cmd = [llvm_ar, "--format=darwin", "rcs", str(out_a)] + [str(files[m]) for m in rem]
    subprocess.run(cmd, capture_output=True, text=True, check=True)
    print(f"  [OK  ] {tag}: removed {len(cands)} test/demo members {cands}, kept {len(rem)}")
    return out_a.read_bytes()


def _clean_archive(path: Path, tmp: Path, llvm_ar: str, llvm_nm: str) -> None:
    data = path.read_bytes()
    tag = path.stem.replace(".", "_")
    if data[:4] == b"\xca\xfe\xba\xbe":
        nfat = struct.unpack(">I", data[4:8])[0]
        slices = []
        changed_any = False
        for i in range(nfat):
            cpu, sub, off, sz, al = struct.unpack(">IIIII", data[8 + 20 * i : 28 + 20 * i])
            cleaned = _clean_slice(data[off : off + sz], f"{tag}_s{i}", tmp, llvm_ar, llvm_nm)
            if cleaned is not None:
                changed_any = True
            slices.append((cpu, sub, al, cleaned if cleaned is not None else data[off : off + sz]))
        if not changed_any:
            print(f"  [SKIP] {path.name} already clean")
            return
        placements = []
        cur = 8 + 20 * nfat
        for cpu, sub, al, b in slices:
            step = 1 << al
            cur = (cur + step - 1) & ~(step - 1)
            placements.append((cpu, sub, cur, len(b), al))
            cur += len(b)
        out = bytearray(struct.pack(">II", 0xCAFEBABE, nfat))
        for p in placements:
            out += struct.pack(">IIIII", *p)
        for (_, _, _, b), (_, _, off2, _, _) in zip(slices, placements):
            if len(out) < off2:
                out += b"\x00" * (off2 - len(out))
            out += b
        path.write_bytes(bytes(out))
    else:
        cleaned = _clean_slice(data, tag, tmp, llvm_ar, llvm_nm)
        if cleaned is not None:
            path.write_bytes(cleaned)
        else:
            print(f"  [SKIP] {path.name} already clean")


def main() -> int:
    parser = argparse.ArgumentParser(description="Strip stray _main test objects from UE iOS Simulator .a archives")
    parser.add_argument("--ue-root", required=True, type=Path)
    parser.add_argument("--xcross-root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()

    llvm_ar = _find_tool(args.xcross_root, "llvm-ar")
    llvm_nm = _find_tool(args.xcross_root, "llvm-nm")
    tmp = args.xcross_root / ".ultragamestudio" / "temp" / "clean_sim_tp"
    tmp.mkdir(parents=True, exist_ok=True)

    for rel in ARCHIVES_REL:
        p = args.ue_root / rel
        if p.exists():
            _clean_archive(p, tmp, llvm_ar, llvm_nm)
        else:
            print(f"  [WARN] Not found: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
