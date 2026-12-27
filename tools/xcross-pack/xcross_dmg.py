#!/usr/bin/env python3
"""
XCodeCross Native Windows Apple Disk Image (.dmg) Builder (Pure Python, Zero External Deps)

Builds a 100% Apple-native, read-only HFS+ filesystem wrapped inside an Apple
Partition Map (APM) + UDIF UDZO (zlib-compressed) .dmg container directly on Windows:
  - Preserves POSIX permissions (0755 for Mach-O/scripts, 0644 for data, 0755 for dirs)
  - Supports native POSIX symlinks (including classic 'Applications -> /Applications'
    drag-install link and macOS .framework 'Versions/Current' symlinks)
  - Produces a standards-compliant UDIF 'koly' trailer + XML blkx plist that is
    directly verifiable by macOS `hdiutil verify` / `hdiutil attach` / Finder AND
    directly code-signable by `rcodesign sign` on Windows!
"""

from __future__ import annotations

import argparse
import base64
import os
import plistlib
import struct
import time
import unicodedata
import uuid
import zlib
from dataclasses import dataclass, field
from pathlib import Path

HFS_EPOCH_DELTA = 2082844800  # seconds between 1904-01-01 and 1970-01-01
HFS_BLOCK_SIZE = 4096
CATALOG_NODE_SIZE = 8192
EXTENTS_NODE_SIZE = 4096

MACH_O_MAGICS = {
    b"\xfe\xed\xfa\xce",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
    b"\xca\xfe\xba\xbf",
    b"\xbf\xba\xfe\xca",
}


def _is_exec_file(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            hdr = f.read(4)
        if hdr in MACH_O_MAGICS or hdr.startswith(b"#!"):
            return True
    except OSError:
        pass
    return path.suffix.lower() in {".dylib", ".so", ".sh", ".command"}


def _hfs_now() -> int:
    return int(time.time()) + HFS_EPOCH_DELTA


def _hfs_nfd_utf16_units(name: str) -> list[int]:
    nfd = unicodedata.normalize("NFD", name)
    raw = nfd.encode("utf-16-be")
    return list(struct.unpack(f">{len(raw) // 2}H", raw))


def _hfs_sort_key(parent_id: int, name: str) -> tuple[int, tuple[int, ...]]:
    """
    HFS+ case-insensitive (FastUnicodeCompare-compatible) sort key.
    Lowercases ASCII & BMP letters after NFD normalization.
    """
    nfd = unicodedata.normalize("NFD", name)
    folded = []
    for ch in nfd:
        o = ord(ch)
        if 0x41 <= o <= 0x5A:
            folded.append(o + 32)
        else:
            lc = ch.lower()
            raw = lc.encode("utf-16-be")
            folded.extend(struct.unpack(f">{len(raw) // 2}H", raw))
    return (parent_id, tuple(folded))


def _encode_hfs_name(name: str) -> bytes:
    units = _hfs_nfd_utf16_units(name)
    return struct.pack(">H", len(units)) + struct.pack(f">{len(units)}H", *units)


def _encode_catalog_key(parent_id: int, name: str) -> bytes:
    name_bytes = _encode_hfs_name(name)
    body = struct.pack(">I", parent_id) + name_bytes
    return struct.pack(">H", len(body)) + body


def _encode_fork_data(logical_size: int, start_block: int, total_blocks: int, clump_size: int = 0) -> bytes:
    extents = [(start_block, total_blocks)] if total_blocks > 0 else []
    while len(extents) < 8:
        extents.append((0, 0))
    out = bytearray(struct.pack(">QII", logical_size, clump_size, total_blocks))
    for sb, bc in extents:
        out.extend(struct.pack(">II", sb, bc))
    assert len(out) == 80
    return bytes(out)


@dataclass
class _Entry:
    cnid: int
    parent_id: int
    name: str
    kind: str  # "dir" | "file" | "symlink"
    mode: int
    mtime: int
    data: bytes = b""
    start_block: int = 0
    block_count: int = 0
    valence: int = 0
    children: list["_Entry"] = field(default_factory=list)


def _collect_tree(
    src_root: Path,
    vol_name: str,
    symlinks_extra: dict[str, str] | None = None,
) -> tuple[_Entry, list[_Entry]]:
    now = _hfs_now()
    root = _Entry(cnid=2, parent_id=1, name=vol_name, kind="dir", mode=0o040755, mtime=now)
    all_entries: list[_Entry] = [root]
    next_cnid = 16

    def walk_dir(host_dir: Path, parent_entry: _Entry) -> None:
        nonlocal next_cnid
        items = sorted(host_dir.iterdir(), key=lambda p: p.name.lower())
        for item in items:
            if item.name in {".DS_Store"}:
                continue
            try:
                st = os.lstat(item)
                mtime = int(st.st_mtime) + HFS_EPOCH_DELTA
            except OSError:
                mtime = now

            if item.is_symlink():
                target = os.readlink(item).replace("\\", "/")
                ent = _Entry(
                    cnid=next_cnid,
                    parent_id=parent_entry.cnid,
                    name=item.name,
                    kind="symlink",
                    mode=0o120777,
                    mtime=mtime,
                    data=target.encode("utf-8"),
                )
                next_cnid += 1
                parent_entry.children.append(ent)
                all_entries.append(ent)
            elif item.is_dir():
                ent = _Entry(
                    cnid=next_cnid,
                    parent_id=parent_entry.cnid,
                    name=item.name,
                    kind="dir",
                    mode=0o040755,
                    mtime=mtime,
                )
                next_cnid += 1
                parent_entry.children.append(ent)
                all_entries.append(ent)
                walk_dir(item, ent)
            elif item.is_file():
                raw = item.read_bytes()
                mode = 0o100755 if _is_exec_file(item) else 0o100644
                ent = _Entry(
                    cnid=next_cnid,
                    parent_id=parent_entry.cnid,
                    name=item.name,
                    kind="file",
                    mode=mode,
                    mtime=mtime,
                    data=raw,
                )
                next_cnid += 1
                parent_entry.children.append(ent)
                all_entries.append(ent)
        parent_entry.valence = len(parent_entry.children)

    walk_dir(src_root, root)

    # Add optional top-level symlinks (e.g., Applications -> /Applications)
    for link_name, link_target in (symlinks_extra or {}).items():
        if any(c.name.lower() == link_name.lower() for c in root.children):
            continue
        ent = _Entry(
            cnid=next_cnid,
            parent_id=root.cnid,
            name=link_name,
            kind="symlink",
            mode=0o120777,
            mtime=now,
            data=link_target.encode("utf-8"),
        )
        next_cnid += 1
        root.children.append(ent)
        all_entries.append(ent)
    root.valence = len(root.children)

    return root, all_entries


def _build_btree_node(
    node_size: int,
    f_link: int,
    b_link: int,
    kind: int,
    height: int,
    records: list[bytes],
) -> bytes:
    buf = bytearray(node_size)
    # BTNodeDescriptor (14 bytes)
    struct.pack_into(">IIbBHH", buf, 0, f_link, b_link, kind, height, len(records), 0)
    pos = 14
    offsets = []
    for rec in records:
        offsets.append(pos)
        buf[pos : pos + len(rec)] = rec
        pos += len(rec)
    offsets.append(pos)  # free space offset
    # Write offsets in reverse order at end of node
    for idx, off in enumerate(offsets):
        struct.pack_into(">H", buf, node_size - 2 * (idx + 1), off)
    return bytes(buf)


def _pack_catalog_btree(entries: list[_Entry]) -> bytes:
    """
    Build a complete, multi-level (height 1..3) HFS+ Catalog B-Tree with
    8192-byte nodes, sorted keys, leaf links, index nodes, and header bitmap.
    """
    # Build all (sort_key, key_bytes, record_bytes) pairs
    items: list[tuple[tuple[int, tuple[int, ...]], bytes, bytes]] = []

    for ent in entries:
        if ent.kind == "dir":
            # Thread record: key = (self.cnid, ""), data = FolderThreadRecord
            t_key = _encode_catalog_key(ent.cnid, "")
            t_rec = struct.pack(">HHI", 3, 0, ent.parent_id) + _encode_hfs_name(ent.name)
            items.append((_hfs_sort_key(ent.cnid, ""), t_key, t_rec))

            # Folder record (except root itself, which only has a thread record + root folder record under parentID=1)
            f_key = _encode_catalog_key(ent.parent_id, ent.name)
            f_rec = struct.pack(
                ">HHII5IIIBBHI16s16sII",
                1,  # kHFSPlusFolderRecord
                0,
                ent.valence,
                ent.cnid,
                ent.mtime,
                ent.mtime,
                ent.mtime,
                ent.mtime,
                0,
                0,  # ownerID
                0,  # groupID
                0,  # adminFlags
                0,  # ownerFlags
                ent.mode,
                0,  # special
                b"\x00" * 16,  # userInfo
                b"\x00" * 16,  # finderInfo
                0,  # textEncoding
                0,  # reserved
            )
            assert len(f_rec) == 88
            items.append((_hfs_sort_key(ent.parent_id, ent.name), f_key, f_rec))
        else:
            # File / Symlink thread record
            t_key = _encode_catalog_key(ent.cnid, "")
            t_rec = struct.pack(">HHI", 4, 0, ent.parent_id) + _encode_hfs_name(ent.name)
            items.append((_hfs_sort_key(ent.cnid, ""), t_key, t_rec))

            if ent.kind == "symlink":
                user_info = b"slnk" + b"rhap" + b"\x00" * 8
            else:
                user_info = b"\x00" * 16

            data_fork = _encode_fork_data(len(ent.data), ent.start_block, ent.block_count)
            rsrc_fork = _encode_fork_data(0, 0, 0)
            f_key = _encode_catalog_key(ent.parent_id, ent.name)
            f_rec = (
                struct.pack(
                    ">HHII5IIIBBHI16s16sII",
                    2,  # kHFSPlusFileRecord
                    0,
                    0,
                    ent.cnid,
                    ent.mtime,
                    ent.mtime,
                    ent.mtime,
                    ent.mtime,
                    0,
                    0,
                    0,
                    0,
                    0,
                    ent.mode,
                    0,
                    user_info,
                    b"\x00" * 16,
                    0,
                    0,
                )
                + data_fork
                + rsrc_fork
            )
            assert len(f_rec) == 248
            items.append((_hfs_sort_key(ent.parent_id, ent.name), f_key, f_rec))

    items.sort(key=lambda x: x[0])
    leaf_records_count = len(items)

    # Pack into leaf nodes (node IDs start at 1)
    # Each record in node requires len(rec) + 2 bytes (offset slot)
    max_payload = CATALOG_NODE_SIZE - 14 - 2  # descriptor + free offset slot
    leaf_groups: list[list[tuple[bytes, bytes]]] = []
    cur_group: list[tuple[bytes, bytes]] = []
    cur_bytes = 0
    for _sk, kbytes, rbytes in items:
        rec = kbytes + rbytes
        need = len(rec) + 2
        if cur_group and (cur_bytes + need > max_payload):
            leaf_groups.append(cur_group)
            cur_group = []
            cur_bytes = 0
        cur_group.append((kbytes, rec))
        cur_bytes += need
    if cur_group:
        leaf_groups.append(cur_group)

    # Build leaf nodes (IDs 1..len(leaf_groups))
    nodes: list[bytes] = [b""]  # placeholder for node 0 (header)
    first_leaf = 1
    last_leaf = len(leaf_groups)
    current_level: list[tuple[bytes, int]] = []  # (first_key_bytes, node_id)

    for idx, grp in enumerate(leaf_groups):
        nid = 1 + idx
        f_link = nid + 1 if idx + 1 < len(leaf_groups) else 0
        b_link = nid - 1 if idx > 0 else 0
        node_bytes = _build_btree_node(
            CATALOG_NODE_SIZE,
            f_link=f_link,
            b_link=b_link,
            kind=-1,  # kBTLeafNode
            height=1,
            records=[r for _k, r in grp],
        )
        nodes.append(node_bytes)
        current_level.append((grp[0][0], nid))

    # Build index levels if more than 1 node at current level
    height = 1
    while len(current_level) > 1:
        height += 1
        index_groups: list[list[tuple[bytes, bytes]]] = []
        cur_ig: list[tuple[bytes, bytes]] = []
        cur_ib = 0
        for first_key, child_nid in current_level:
            irec = first_key + struct.pack(">I", child_nid)
            need = len(irec) + 2
            if cur_ig and (cur_ib + need > max_payload):
                index_groups.append(cur_ig)
                cur_ig = []
                cur_ib = 0
            cur_ig.append((first_key, irec))
            cur_ib += need
        if cur_ig:
            index_groups.append(cur_ig)

        next_level: list[tuple[bytes, int]] = []
        base_nid = len(nodes)
        for idx, grp in enumerate(index_groups):
            nid = base_nid + idx
            f_link = nid + 1 if idx + 1 < len(index_groups) else 0
            b_link = nid - 1 if idx > 0 else 0
            node_bytes = _build_btree_node(
                CATALOG_NODE_SIZE,
                f_link=f_link,
                b_link=b_link,
                kind=0,  # kBTIndexNode
                height=height,
                records=[r for _k, r in grp],
            )
            nodes.append(node_bytes)
            next_level.append((grp[0][0], nid))
        current_level = next_level

    root_node = current_level[0][1]
    total_nodes = len(nodes)

    # Header Node (Node 0)
    header_rec = struct.pack(
        ">HIIIIHHIIHIBBI64s",
        height,  # treeDepth
        root_node,
        leaf_records_count,
        first_leaf,
        last_leaf,
        CATALOG_NODE_SIZE,
        516,  # maxKeyLength
        total_nodes,
        0,  # freeNodes
        0,  # reserved1
        CATALOG_NODE_SIZE * 4,  # clumpSize
        0,  # kHFSBTreeType
        0xCF,  # kHFSCaseFolding
        0x00000006,  # kBTBigKeysMask | kBTVariableIndexKeysMask
        b"\x00" * 64,
    )
    assert len(header_rec) == 106
    user_data_rec = b"\x00" * 128
    map_size = CATALOG_NODE_SIZE - 14 - 106 - 128 - 8
    map_rec = bytearray(map_size)
    for nid in range(total_nodes):
        map_rec[nid // 8] |= 1 << (7 - (nid % 8))

    nodes[0] = _build_btree_node(
        CATALOG_NODE_SIZE,
        f_link=0,
        b_link=0,
        kind=1,  # kBTHeaderNode
        height=0,
        records=[header_rec, user_data_rec, bytes(map_rec)],
    )
    return b"".join(nodes)


def _pack_empty_extents_btree() -> bytes:
    header_rec = struct.pack(
        ">HIIIIHHIIHIBBI64s",
        0,  # treeDepth
        0,  # rootNode
        0,  # leafRecords
        0,  # firstLeafNode
        0,  # lastLeafNode
        EXTENTS_NODE_SIZE,
        10,  # maxKeyLength
        1,  # totalNodes
        0,  # freeNodes
        0,
        EXTENTS_NODE_SIZE * 4,
        0,
        0,
        0x00000002,  # kBTBigKeysMask
        b"\x00" * 64,
    )
    user_data_rec = b"\x00" * 128
    map_size = EXTENTS_NODE_SIZE - 14 - 106 - 128 - 8
    map_rec = bytearray(map_size)
    map_rec[0] = 0x80  # node 0 used
    return _build_btree_node(
        EXTENTS_NODE_SIZE,
        f_link=0,
        b_link=0,
        kind=1,
        height=0,
        records=[header_rec, user_data_rec, bytes(map_rec)],
    )


def build_hfsplus_image(
    src_dir: Path,
    vol_name: str,
    applications_link: bool = True,
    extra_symlinks: dict[str, str] | None = None,
) -> bytes:
    """Build a complete read-only HFS+ raw filesystem image in memory."""
    symlinks = dict(extra_symlinks or {})
    if applications_link:
        symlinks.setdefault("Applications", "/Applications")

    root, all_entries = _collect_tree(src_dir, vol_name, symlinks_extra=symlinks)
    now = _hfs_now()

    extents_bytes = _pack_empty_extents_btree()
    extents_blocks = (len(extents_bytes) + HFS_BLOCK_SIZE - 1) // HFS_BLOCK_SIZE

    # Dry-run catalog to determine exact catalog block count (independent of start_block values)
    dummy_catalog = _pack_catalog_btree(all_entries)
    catalog_blocks = (len(dummy_catalog) + HFS_BLOCK_SIZE - 1) // HFS_BLOCK_SIZE

    # Calculate data blocks needed for all files & symlinks
    data_blocks_total = 0
    for ent in all_entries:
        if ent.kind in ("file", "symlink") and len(ent.data) > 0:
            ent.block_count = (len(ent.data) + HFS_BLOCK_SIZE - 1) // HFS_BLOCK_SIZE
            data_blocks_total += ent.block_count

    # Compute allocation bitmap blocks iteratively (fixed point in 2 passes)
    # Layout:
    #   Block 0: Boot + Primary Volume Header
    #   [1 .. 1+alloc_blocks-1]: Allocation File
    #   [extents]: Extents Overflow B-Tree
    #   [catalog]: Catalog B-Tree
    #   [file data]: Contiguous data forks
    #   [padding free blocks]: small cushion (16 blocks)
    #   [last block]: Alternate Volume Header
    alloc_blocks = 1
    for _ in range(4):
        used_before_tail = 1 + alloc_blocks + extents_blocks + catalog_blocks + data_blocks_total
        total_blocks = max(used_before_tail + 16 + 1, 256)
        bitmap_bytes_needed = (total_blocks + 7) // 8
        new_alloc_blocks = (bitmap_bytes_needed + HFS_BLOCK_SIZE - 1) // HFS_BLOCK_SIZE
        if new_alloc_blocks == alloc_blocks:
            break
        alloc_blocks = new_alloc_blocks

    used_before_tail = 1 + alloc_blocks + extents_blocks + catalog_blocks + data_blocks_total
    total_blocks = max(used_before_tail + 16 + 1, 256)

    alloc_start = 1
    extents_start = alloc_start + alloc_blocks
    catalog_start = extents_start + extents_blocks
    data_cursor = catalog_start + catalog_blocks

    # Assign contiguous start blocks to every file/symlink
    for ent in all_entries:
        if ent.kind in ("file", "symlink") and ent.block_count > 0:
            ent.start_block = data_cursor
            data_cursor += ent.block_count

    assert data_cursor == used_before_tail

    # Build final Catalog B-Tree now that start_block values are finalized
    catalog_bytes = _pack_catalog_btree(all_entries)
    assert (len(catalog_bytes) + HFS_BLOCK_SIZE - 1) // HFS_BLOCK_SIZE == catalog_blocks

    # Build Allocation Bitmap (mark blocks 0..used_before_tail-1 and last block used)
    alloc_bytes = bytearray(alloc_blocks * HFS_BLOCK_SIZE)
    def mark_used(blk: int) -> None:
        alloc_bytes[blk // 8] |= 1 << (7 - (blk % 8))

    for b in range(used_before_tail):
        mark_used(b)
    mark_used(total_blocks - 1)

    allocated_count = used_before_tail + 1
    free_blocks = total_blocks - allocated_count

    file_count = sum(1 for e in all_entries if e.kind in ("file", "symlink"))
    folder_count = sum(1 for e in all_entries if e.kind == "dir" and e.cnid != 2)
    next_cnid = max(e.cnid for e in all_entries) + 1

    # Assemble HFSPlusVolumeHeader (512 bytes)
    vol_hdr = (
        struct.pack(
            ">2sHI4s15IQ32s",
            b"H+",  # signature
            4,  # version
            0x00008100,  # kHFSVolumeUnmountedBit | kHFSVolumeSoftwareLockBit
            b"HFSJ",  # lastMountedVersion
            0,  # journalInfoBlock
            now,  # createDate
            now,  # modifyDate
            0,  # backupDate
            now,  # checkedDate
            file_count,
            folder_count,
            HFS_BLOCK_SIZE,
            total_blocks,
            free_blocks,
            used_before_tail,  # nextAllocation
            65536,  # rsrcClumpSize
            65536,  # dataClumpSize
            next_cnid,
            1,  # writeCount
            1,  # encodingsBitmap
            b"\x00" * 32,  # finderInfo
        )
        + _encode_fork_data(alloc_blocks * HFS_BLOCK_SIZE, alloc_start, alloc_blocks, HFS_BLOCK_SIZE)
        + _encode_fork_data(len(extents_bytes), extents_start, extents_blocks, EXTENTS_NODE_SIZE * 4)
        + _encode_fork_data(len(catalog_bytes), catalog_start, catalog_blocks, CATALOG_NODE_SIZE * 4)
        + _encode_fork_data(0, 0, 0)  # attributesFile
        + _encode_fork_data(0, 0, 0)  # startupFile
    )
    assert len(vol_hdr) == 512

    # Write final raw HFS+ image
    img = bytearray(total_blocks * HFS_BLOCK_SIZE)
    img[1024 : 1024 + 512] = vol_hdr
    img[alloc_start * HFS_BLOCK_SIZE : alloc_start * HFS_BLOCK_SIZE + len(alloc_bytes)] = alloc_bytes
    img[extents_start * HFS_BLOCK_SIZE : extents_start * HFS_BLOCK_SIZE + len(extents_bytes)] = extents_bytes
    img[catalog_start * HFS_BLOCK_SIZE : catalog_start * HFS_BLOCK_SIZE + len(catalog_bytes)] = catalog_bytes

    for ent in all_entries:
        if ent.kind in ("file", "symlink") and ent.data:
            off = ent.start_block * HFS_BLOCK_SIZE
            img[off : off + len(ent.data)] = ent.data

    # Alternate Volume Header at total_size - 1024
    alt_off = len(img) - 1024
    img[alt_off : alt_off + 512] = vol_hdr
    return bytes(img)


# ============================================================================
# Apple Partition Map (APM) + UDIF UDZO (.dmg) Packager
# ============================================================================

def _apm_entry(
    map_entries: int,
    pblock_start: int,
    pblock_count: int,
    name: str,
    ptype: str,
    status: int = 0x33,
) -> bytes:
    buf = bytearray(512)
    struct.pack_into(
        ">2sHIII32s32sIII",
        buf,
        0,
        b"PM",
        0,
        map_entries,
        pblock_start,
        pblock_count,
        name.encode("ascii", errors="replace")[:32].ljust(32, b"\x00"),
        ptype.encode("ascii", errors="replace")[:32].ljust(32, b"\x00"),
        0,  # lgDataStart
        pblock_count,  # dataCnt
        status,
    )
    return bytes(buf)


def _pack_mish_table(
    blocks_id: int,
    first_sector: int,
    sector_count: int,
    data_offset: int,
    crc32_val: int,
    chunks: list[tuple[int, int, int, int, int]],
) -> bytes:
    """
    Build a 204-byte 'mish' header followed by 40-byte BLKXChunkEntry records
    plus the 0xFFFFFFFF terminator chunk.
    chunk tuple: (entry_type, sector_number, sector_count, comp_offset, comp_length)
    """
    all_chunks = list(chunks) + [(0xFFFFFFFF, sector_count, 0, 0, 0)]
    hdr = bytearray(204)
    # mish header: signature(4), version(4), first_sector(8), sector_count(8),
    # data_offset(8), buffers_needed(4), block_descriptors(4), reserved(24),
    # checksum(136 @ offset 64), blocks_run_count(4 @ offset 200)
    struct.pack_into(
        ">4sIQQQIi",
        hdr,
        0,
        b"mish",
        1,
        first_sector,
        sector_count,
        data_offset,
        0x00000208,
        blocks_id,
    )
    # Checksum block at offset 64: type=2 (CRC32), size=32 bits, data[0]=crc32
    struct.pack_into(">III", hdr, 64, 2, 32, crc32_val & 0xFFFFFFFF)
    struct.pack_into(">I", hdr, 200, len(all_chunks))
    out = bytearray(hdr)
    for etype, sec_no, sec_cnt, coff, clen in all_chunks:
        out.extend(struct.pack(">IIQQQQ", etype, 0, sec_no, sec_cnt, coff, clen))
    return bytes(out)


def create_udzo_dmg_from_dir(
    src_dir: Path,
    dmg_out: Path,
    vol_name: str,
    applications_link: bool = True,
    extra_symlinks: dict[str, str] | None = None,
    compression_level: int = 6,
) -> dict:
    """Build a native UDIF UDZO .dmg from a staging directory on pure Windows."""
    hfs_raw = build_hfsplus_image(
        src_dir=src_dir,
        vol_name=vol_name,
        applications_link=applications_link,
        extra_symlinks=extra_symlinks,
    )
    assert len(hfs_raw) % 512 == 0
    hfs_sectors = len(hfs_raw) // 512
    apm_start = 1
    apm_sectors = 63
    hfs_start = 64
    free_start = hfs_start + hfs_sectors
    free_sectors = 16
    total_sectors = free_start + free_sectors

    # Build Sector 0: Driver Descriptor Map (DDM)
    ddm = bytearray(512)
    struct.pack_into(">2sHI", ddm, 0, b"ER", 512, total_sectors)

    # Build Sectors 1..63: Apple Partition Map (3 entries)
    apm = bytearray(apm_sectors * 512)
    apm[0:512] = _apm_entry(3, apm_start, apm_sectors, "Apple", "Apple_partition_map", 0x03)
    apm[512:1024] = _apm_entry(3, hfs_start, hfs_sectors, vol_name, "Apple_HFS", 0x33)
    apm[1024:1536] = _apm_entry(3, free_start, free_sectors, "", "Apple_Free", 0x00)

    # Compress partitions into UDIF Data Fork & build blkx mish entries
    data_fork = bytearray()
    blkx_entries: list[dict] = []
    mish_crcs: list[int] = []

    def add_partition_raw(part_id: int, name: str, first_sec: int, raw_bytes: bytes) -> None:
        sec_cnt = len(raw_bytes) // 512
        part_crc = zlib.crc32(raw_bytes) & 0xFFFFFFFF
        mish_crcs.append(part_crc)
        base_off = len(data_fork)
        comp = zlib.compress(raw_bytes, level=compression_level)
        if len(comp) < len(raw_bytes):
            data_fork.extend(comp)
            chunks = [(0x80000005, 0, sec_cnt, 0, len(comp))]
        else:
            data_fork.extend(raw_bytes)
            chunks = [(0x00000001, 0, sec_cnt, 0, len(raw_bytes))]
        mish = _pack_mish_table(part_id, first_sec, sec_cnt, base_off, part_crc, chunks)
        blkx_entries.append({
            "Attributes": "0x0050",
            "CFName": name,
            "Data": mish,
            "ID": str(part_id),
            "Name": name,
        })

    # Partition -1: Driver Descriptor Map (sector 0)
    add_partition_raw(-1, "Driver Descriptor Map (DDM : 0)", 0, bytes(ddm))
    # Partition 0: Apple Partition Map (sectors 1..63)
    add_partition_raw(0, "Apple (Apple_partition_map : 1)", apm_start, bytes(apm))

    # Partition 1: HFS+ volume chunked at 256KB (512 sectors)
    # Note: Apple UDIF CRC32 skips Zero-Fill (0x00000002) chunks!
    chunk_sectors = 512
    hfs_crc = 0
    hfs_base_off = len(data_fork)
    hfs_chunks: list[tuple[int, int, int, int, int]] = []
    sec_pos = 0
    while sec_pos < hfs_sectors:
        take_sec = min(chunk_sectors, hfs_sectors - sec_pos)
        b_start = sec_pos * 512
        block = hfs_raw[b_start : b_start + take_sec * 512]
        rel_off = len(data_fork) - hfs_base_off
        if not any(block):
            # Zero-fill chunk (0x00000002) - excluded from UDIF partition CRC32
            hfs_chunks.append((0x00000002, sec_pos, take_sec, rel_off, 0))
        else:
            hfs_crc = zlib.crc32(block, hfs_crc) & 0xFFFFFFFF
            comp = zlib.compress(block, level=compression_level)
            if len(comp) < len(block):
                data_fork.extend(comp)
                hfs_chunks.append((0x80000005, sec_pos, take_sec, rel_off, len(comp)))
            else:
                data_fork.extend(block)
                hfs_chunks.append((0x00000001, sec_pos, take_sec, rel_off, len(block)))
        sec_pos += take_sec

    mish_crcs.append(hfs_crc)
    hfs_mish = _pack_mish_table(1, hfs_start, hfs_sectors, hfs_base_off, hfs_crc, hfs_chunks)
    blkx_entries.append({
        "Attributes": "0x0050",
        "CFName": f"{vol_name} (Apple_HFS : 2)",
        "Data": hfs_mish,
        "ID": "1",
        "Name": f"{vol_name} (Apple_HFS : 2)",
    })

    # Partition 2: Apple_Free (zero-filled -> CRC32 = 0)
    free_crc = 0
    mish_crcs.append(free_crc)
    free_mish = _pack_mish_table(
        2,
        free_start,
        free_sectors,
        len(data_fork),
        free_crc,
        [(0x00000002, 0, free_sectors, 0, 0)],
    )
    blkx_entries.append({
        "Attributes": "0x0050",
        "CFName": " (Apple_Free : 3)",
        "Data": free_mish,
        "ID": "2",
        "Name": " (Apple_Free : 3)",
    })

    # Build XML plist resource fork
    plist_obj = {
        "resource-fork": {
            "blkx": blkx_entries,
            "plst": [
                {
                    "Attributes": "0x0050",
                    "CFName": "",
                    "Data": b"\x00" * 1024,
                    "ID": "0",
                    "Name": "",
                }
            ],
        }
    }
    xml_bytes = plistlib.dumps(plist_obj, fmt=plistlib.FMT_XML, sort_keys=True)

    data_fork_len = len(data_fork)
    data_fork_crc = zlib.crc32(data_fork) & 0xFFFFFFFF
    main_crc_buf = b"".join(struct.pack(">I", c) for c in mish_crcs)
    main_crc = zlib.crc32(main_crc_buf) & 0xFFFFFFFF

    # Build 512-byte UDIF 'koly' trailer (exact Apple UDIF byte offsets)
    koly = bytearray(512)
    struct.pack_into(">4sIII", koly, 0, b"koly", 4, 512, 1)
    struct.pack_into(">QQQQQ", koly, 16, 0, 0, data_fork_len, 0, 0)
    struct.pack_into(">II", koly, 56, 1, 1)  # SegmentNumber=1, SegmentCount=1
    koly[64:80] = uuid.uuid4().bytes  # SegmentID (16 bytes)
    # DataForkChecksum at offset 80 (136 bytes: type u32, size u32, data[32] u32)
    struct.pack_into(">III", koly, 80, 2, 32, data_fork_crc)
    # XmlOffset, XmlLength at offset 216
    struct.pack_into(">QQ", koly, 216, data_fork_len, len(xml_bytes))
    # CodeSignatureOffset, CodeSignatureLength at offset 232..248 (zero until rcodesign signs)
    # Reserved 120 bytes (offset 232..352)
    # Master Checksum at offset 352 (136 bytes: type u32, size u32, data[32] u32)
    struct.pack_into(">III", koly, 352, 2, 32, main_crc)
    # ImageVariant (1 = UDIF device image) at offset 488, SectorCount at offset 492
    struct.pack_into(">IQ", koly, 488, 1, total_sectors)

    dmg_out.parent.mkdir(parents=True, exist_ok=True)
    with open(dmg_out, "wb") as f:
        f.write(data_fork)
        f.write(xml_bytes)
        f.write(koly)

    return {
        "dmg_path": str(dmg_out),
        "volume_name": vol_name,
        "hfs_uncompressed_bytes": len(hfs_raw),
        "dmg_bytes": dmg_out.stat().st_size,
        "total_sectors": total_sectors,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="XCodeCross Native Windows HFS+ UDZO .dmg Builder")
    ap.add_argument("--src-dir", required=True, type=Path, help="Staging directory (e.g. containing MyApp.app)")
    ap.add_argument("--out", required=True, type=Path, help="Output .dmg file path")
    ap.add_argument("--volname", required=True, help="Mounted macOS volume name")
    ap.add_argument("--no-applications-link", action="store_true", help="Do not add /Applications drag-install symlink")
    ap.add_argument("--compression", type=int, default=6, choices=range(0, 10))
    args = ap.parse_args()

    info = create_udzo_dmg_from_dir(
        src_dir=args.src_dir,
        dmg_out=args.out,
        vol_name=args.volname,
        applications_link=not args.no_applications_link,
        compression_level=args.compression,
    )
    print(
        f"[OK] Built UDZO .dmg: {info['dmg_path']} "
        f"(vol={info['volume_name']}, raw={info['hfs_uncompressed_bytes']:,}B -> dmg={info['dmg_bytes']:,}B)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
