"""Ordered, resumable resource transfer into one iOS development app's container."""

from __future__ import annotations

import fnmatch
import hashlib
import stat
import unicodedata
import uuid
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from .errors import XCrossDeviceError

_CHUNK = 4 * 1024 * 1024


@dataclass(frozen=True)
class _File:
    source: Path
    target: PurePosixPath
    size: int
    mtime: int

    @property
    def partial(self) -> PurePosixPath:
        return self.target.with_name(self.target.name + ".xcross.part")

    def check_source(self) -> None:
        st = _local_stat(self.source)
        if (st.st_size, st.st_mtime_ns) != (self.size, self.mtime):
            raise XCrossDeviceError(f"同步期间源文件有变化，请重新检查资源 {self.source}")


def _local_stat(path: Path):
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise XCrossDeviceError(f"源路径不能经过符号链接或重解析点 {path}")
    return st


def _entries(path: Path, target: str):
    st = _local_stat(path)
    if stat.S_ISREG(st.st_mode):
        yield _File(path, PurePosixPath(target), st.st_size, st.st_mtime_ns)
    elif stat.S_ISDIR(st.st_mode):
        for child in sorted(path.iterdir()):
            yield from _entries(child, target.rstrip("/") + "/" + child.name)
    else:
        raise XCrossDeviceError(f"资源必须是普通文件或目录 {path}")


def _expand(source: Path, dest: str):
    if not dest or dest.startswith("/") or "\\" in dest or ":" in dest or "\0" in dest:
        raise XCrossDeviceError(f"需要沙盒内的相对 POSIX 路径 {dest!r}")
    if any(p in ("", ".", "..") for p in dest.removesuffix("/").split("/")):
        raise XCrossDeviceError(f"不合法的沙盒路径 {dest!r}")
    if (
        any("*" in part or "?" in part for part in source.parent.parts if part != source.anchor)
        or "**" in source.name
    ):
        raise XCrossDeviceError(f"通配符只允许用于单层文件名 {source}")
    for parent in reversed(source.parents):
        _local_stat(parent)
    if "*" in source.name or "?" in source.name or ("[" in source.name and not source.exists()):
        for match in sorted(source.parent.iterdir()):
            if fnmatch.fnmatch(match.name, source.name) and not stat.S_ISDIR(_local_stat(match).st_mode):
                yield from _entries(match, dest.rstrip("/") + "/" + match.name)
    else:
        if dest.endswith("/") and not stat.S_ISDIR(_local_stat(source).st_mode):
            raise XCrossDeviceError(f"单文件映射须包含目标文件名 {dest}")
        yield from _entries(source, dest)


def _key(path: PurePosixPath) -> str:
    return unicodedata.normalize("NFC", str(path)).casefold()


def _plan(mappings: list[tuple[Path, str]]):
    # Parents precede their children. Reserve both final and staging names.
    paths: dict[str, tuple[PurePosixPath, bool]] = {}
    files = []
    for source, dest in mappings:
        count = len(files)
        for item in _expand(source, dest):
            if any(c in str(item.target) for c in "\\:"):
                raise XCrossDeviceError(f"不合法的目标文件名 {item.target}")
            leaves = (item.target, item.partial)
            for path in [*reversed(item.target.parents), *leaves]:
                is_dir = path not in leaves
                key = _key(path)
                if key in paths and (not is_dir or paths[key] != (path, True)):
                    raise XCrossDeviceError(f"资源映射存在文件名或目录冲突 {path}")
                paths[key] = path, is_dir
            files.append(item)
        if len(files) == count:
            raise XCrossDeviceError(f"没有匹配的资源文件 {source}")
    if not files:
        raise XCrossDeviceError("缺少资源映射")
    return files, paths


def _check_remote(st: dict, path: PurePosixPath, directory: bool = False):
    if (
        st["st_ifmt"] != ("S_IFDIR" if directory else "S_IFREG")
        or st.get("LinkTarget")
        or (not directory and int(st.get("st_nlink", 1)) != 1)
    ):
        raise XCrossDeviceError(f"沙盒目标类型不匹配或存在链接 {path}")


async def _preflight(afc, files, paths):
    existing = {PurePosixPath("."): 0}
    missing_dirs = []
    listed = set()
    for path, directory in paths.values():
        if path == PurePosixPath("."):
            continue
        if path.parent in existing and path.parent not in listed:
            listed.add(path.parent)
            root = "/" if path.parent == PurePosixPath(".") else str(path.parent)
            for name in await afc.listdir(root):
                remote = path.parent / name
                entry = paths.get(_key(remote))
                if not entry:
                    continue
                expected, is_dir = entry
                if remote != expected:
                    raise XCrossDeviceError(f"沙盒已有大小写或规范化冲突的路径 {remote}")
                st = await afc.stat(str(remote))
                _check_remote(st, remote, is_dir)
                existing[remote] = 0 if is_dir else int(st["st_size"])
        if directory and path not in existing:
            missing_dirs.append(path)

    required = 0
    for item in files:
        size = existing.get(item.target)
        offset = existing.get(item.partial, 0)
        if (size is not None and size != item.size) or not 0 <= offset <= item.size:
            raise XCrossDeviceError(f"已有文件或断点大小不匹配 {item.target}")
        if size is None:
            required += item.size - offset
    free = int((await afc.get_device_info())["FSFreeBytes"])
    if required > free:
        raise XCrossDeviceError(f"设备空间不足，需要 {required} 字节，可用 {free} 字节")
    for path in missing_dirs:
        await afc.makedirs(str(path))
        _check_remote(await afc.stat(str(path)), path, directory=True)
    return existing


async def _write_chunks(afc, handle, src, digest):
    try:
        while data := src.read(_CHUNK):
            await afc.fwrite(handle, data)
            digest.update(data)
    finally:
        await afc.fclose(handle)


async def _verify_upload(afc, path: PurePosixPath, size: int, digest: bytes):
    st = await afc.stat(str(path))
    _check_remote(st, path)
    if int(st["st_size"]) != size or await afc.get_file_hash(str(path)) != digest:
        raise XCrossDeviceError(f"设备端文件校验失败 {path}")


@asynccontextmanager
async def staged_ipa(lc, source: Path):
    """Keep a verified, uniquely named AFC upload only for the duration of installation."""
    from pymobiledevice3.services.afc import AfcService
    from pymobiledevice3.services.installation_proxy import TEMP_REMOTE_BASEDIR

    folder = PurePosixPath(TEMP_REMOTE_BASEDIR)
    target = folder / f"{uuid.uuid4()}.ipa"
    before = source.stat()
    async with AfcService(lc) as afc:
        if not await afc.exists(str(folder)):
            await afc.makedirs(str(folder))
        _check_remote(await afc.stat(str(folder)), folder, directory=True)
        if await afc.exists(str(target)):
            raise XCrossDeviceError(f"安装暂存路径已被占用 {target}")
        with source.open("rb") as src:
            digest = hashlib.sha1(usedforsecurity=False)
            handle = await afc.fopen(str(target), "a")
            try:
                await _write_chunks(afc, handle, src, digest)
                after = source.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise XCrossDeviceError(f"上传期间安装包有变化 {source}")
                await _verify_upload(afc, target, before.st_size, digest.digest())
                yield str(target)
            finally:
                # The installer can consume the file. Never mask its error on a broken connection.
                with suppress(Exception):
                    await afc.rm_single(str(target), force=True)


async def _transfer(afc, item: _File, existing: dict) -> int:
    item.check_source()
    digest = hashlib.sha1(usedforsecurity=False)  # AFC GET_FILE_HASH uses SHA-1.
    with item.source.open("rb") as src:
        present = item.target in existing
        path = item.target if present else item.partial
        offset = existing.get(path, 0)
        if path in existing:
            st = await afc.stat(str(path))
            _check_remote(st, path)
            if int(st["st_size"]) != offset:
                raise XCrossDeviceError(f"同步期间设备文件大小有变化 {path}")
            remaining = offset
            while remaining:
                data = src.read(min(remaining, _CHUNK))
                if not data:
                    raise XCrossDeviceError(f"读取源文件提前结束 {item.source}")
                digest.update(data)
                remaining -= len(data)
            if digest.digest() != await afc.get_file_hash(str(path)):
                raise XCrossDeviceError(f"已有文件或续传前缀内容不一致，拒绝覆盖 {path}")
            if present:
                item.check_source()
                return 0
        temp = str(item.partial)
        if (await afc.exists(temp)) != (path in existing):
            raise XCrossDeviceError(f"同步期间临时文件有变化 {temp}")
        handle = await afc.fopen(temp, "a")
        await _write_chunks(afc, handle, src, digest)
        item.check_source()
    await _verify_upload(afc, item.partial, item.size, digest.digest())
    if await afc.exists(str(item.target)):
        raise XCrossDeviceError(f"同步期间目标文件已出现，拒绝覆盖 {item.target}")
    await afc.rename(temp, str(item.target))
    return item.size - offset


@asynccontextmanager
async def _container(bundle_id: str, udid: str):
    from pymobiledevice3.services.house_arrest import HouseArrestService

    from .session import lockdown_context

    async with lockdown_context(udid=udid) as lc:
        afc = await HouseArrestService.create(lc, bundle_id=bundle_id, documents_only=False)
        try:
            yield afc
        finally:
            await afc.close()


async def sync_resources(
    bundle_id: str, mappings: list[tuple[Path, str]], *, udid: str, dry_run: bool = False
) -> dict[str, Any]:
    """Keep mapping order, so a final activation file is published only after the data."""
    files, paths = _plan(mappings)
    result: dict[str, Any] = {
        "bundle_id": bundle_id,
        "dry_run": dry_run,
        "file_count": len(files),
        "total_bytes": sum(f.size for f in files),
        "sent_bytes": 0,
        "skipped_files": 0,
        "resumed_files": 0,
    }
    if dry_run:
        result["destinations"] = [str(f.target) for f in files[:100]]
        result["destinations_truncated"] = len(files) > 100
        return result
    if not bundle_id or not udid:
        raise XCrossDeviceError("同步资源需要指定设备和目标 App")
    async with _container(bundle_id, udid) as afc:
        existing = await _preflight(afc, files, paths)
        for item in files:
            result["sent_bytes"] += await _transfer(afc, item, existing)
            if item.target in existing:
                result["skipped_files"] += 1
            elif existing.get(item.partial, 0):
                result["resumed_files"] += 1
    return result
