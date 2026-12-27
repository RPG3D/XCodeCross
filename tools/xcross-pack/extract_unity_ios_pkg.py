#!/usr/bin/env python3
"""Extract files from a Unity Mac iOS Support .pkg without 7-Zip or macOS xar.

Handles the exact layout found in Unity iOS targetsupport .pkg files:
  - xar archive (big-endian header 28 bytes)
  - TOC zlib-compressed XML; Payload entry located inside its own <file>...</file>
    block (offset/length tag order varies)
  - Payload bytes are gzip-compressed cpio even when TOC encoding says octet-stream
  - cpio '070707' odc ASCII format (76-byte header, no 4-byte alignment), with AppleDouble
    '._*' entries skipped
"""
from __future__ import annotations

import argparse
import os
import re
import struct
import sys
import zlib
from pathlib import Path


def iter_cpio(buf: bytes):
    pos = 0
    n = len(buf)
    while pos + 76 <= n:
        hdr = buf[pos:pos + 76]
        if hdr[:6] != b"070707":
            raise ValueError(f"bad cpio magic at offset {pos}: {hdr[:6]!r}")
        namesize = int(hdr[59:65], 8)
        filesize = int(hdr[65:76], 8)
        name_start = pos + 76
        name = buf[name_start:name_start + namesize - 1].decode("utf-8", "replace")
        data_start = name_start + namesize
        data = buf[data_start:data_start + filesize]
        pos = data_start + filesize
        if name == "TRAILER!!!":
            break
        yield name, data


def find_payload_entry(pkg_path: Path) -> tuple[int, int]:
    with open(pkg_path, "rb") as f:
        hdr = f.read(28)
        magic, hsize, _ver, tcsize, _tcclen, _csum = struct.unpack(">4sHHQQI", hdr)
        if magic != b"xar!":
            raise ValueError(f"not a xar file: {pkg_path}")
        f.seek(hsize)
        toc = zlib.decompress(f.read(tcsize)).decode("utf-8", "replace")
    for block in re.findall(r"<file\b[^>]*>.*?</file>", toc, re.S):
        if "<name>Payload</name>" not in block:
            continue
        mo = re.search(r"<offset>(\d+)</offset>", block)
        ml = re.search(r"<length>(\d+)</length>", block)
        if mo and ml:
            return hsize + tcsize + int(mo.group(1)), int(ml.group(1))
    raise RuntimeError("Payload entry not found in xar TOC")


def extract_matching(pkg_path: Path, out_dir: Path, patterns: list[str], list_only: bool = False) -> list[dict]:
    offset, length = find_payload_entry(pkg_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    with open(pkg_path, "rb") as f:
        f.seek(offset)
        raw = f.read(length)
    if raw[:2] == b"\x1f\x8b":
        dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
        payload = dec.decompress(raw)
    else:
        payload = raw
    del raw

    for name, data in iter_cpio(payload):
        base = name.replace("\\", "/").lstrip("./")
        fname = base.rsplit("/", 1)[-1]
        if fname.startswith("._"):
            continue
        hit = not patterns or any(pat in base or pat in fname for pat in patterns)
        if hit and not list_only:
            dst = out_dir / fname
            dst.write_bytes(data)
            results.append({"name": fname, "size": len(data), "path": str(dst)})
        elif hit:
            results.append({"name": fname, "size": len(data)})
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pkg", type=Path, help="Path to iOS targetsupport .pkg")
    ap.add_argument("--out-dir", type=Path, default=Path("extracted_ios_pkg"))
    ap.add_argument("--match", action="append", default=[], help="Substring filter on path/filename (repeatable)")
    ap.add_argument("--list-only", action="store_true")
    args = ap.parse_args()
    rows = extract_matching(args.pkg, args.out_dir, args.match, args.list_only)
    for r in rows:
        print(f"{r['size']:>12}  {r['name']}")
    print(f"total matched: {len(rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
