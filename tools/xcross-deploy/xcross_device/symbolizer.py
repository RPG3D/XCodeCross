"""Pure-Windows Apple .ips JSON crash report parser & llvm-symbolizer engine."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from .doctor import find_llvm_tool
from .ipa_inspect import inspect_macho_file


def normalize_uuid(raw: str | None) -> str:
    if not raw:
        return ""
    return raw.replace("-", "").strip().upper()


def parse_ips_file(ips_path: Path) -> dict[str, Any]:
    """Parse Apple iOS 15+ two-part JSON .ips crash report (header JSON line + payload JSON)."""
    text = ips_path.read_text(encoding="utf-8", errors="replace").strip()
    if not text:
        raise ValueError(f"Empty .ips file: {ips_path}")

    lines = text.splitlines()
    header: dict[str, Any] = {}
    payload: dict[str, Any] = {}
    try:
        header = json.loads(lines[0])
        rest = "\n".join(lines[1:]).strip()
        if rest:
            payload = json.loads(rest)
    except json.JSONDecodeError:
        # Fallback: single JSON document
        payload = json.loads(text)

    bug_type = str(header.get("bug_type") or payload.get("bug_type") or "")
    is_jetsam = bug_type == "298" or "largestProcess" in payload or "memoryStatus" in payload

    used_images = payload.get("usedImages", [])
    threads = payload.get("threads", [])
    faulting_idx = payload.get("faultingThread")

    exception = payload.get("exception", {})
    termination = payload.get("termination", {})

    return {
        "file": str(ips_path),
        "name": ips_path.name,
        "bug_type": bug_type,
        "is_jetsam": is_jetsam,
        "app_name": header.get("app_name") or payload.get("procName"),
        "bundle_id": header.get("bundleID") or payload.get("bundleInfo", {}).get("CFBundleIdentifier"),
        "timestamp": header.get("timestamp") or payload.get("captureTime"),
        "os_version": header.get("os_version") or payload.get("osVersion", {}).get("train"),
        "pid": payload.get("pid"),
        "exception": exception,
        "termination": termination,
        "faulting_thread": faulting_idx,
        "largest_process": payload.get("largestProcess"),
        "memory_status": payload.get("memoryStatus"),
        "used_images": used_images,
        "threads": threads,
    }


def index_symbol_binaries(paths: list[Path]) -> dict[str, dict[str, Any]]:
    """Scan binary files / .dSYM bundles / directories and map normalized UUID -> {path, text_vmaddr}."""
    index: dict[str, dict[str, Any]] = {}
    candidates: list[Path] = []
    for p in paths:
        if not p.exists():
            continue
        if p.is_file():
            candidates.append(p)
        else:
            for item in p.rglob("*"):
                if not item.is_file():
                    continue
                if item.suffix.lower() in {".txt", ".json", ".plist", ".png", ".jpg", ".log", ".ips", ".py", ".md", ".o", ".a", ".d"}:
                    continue
                if item.stat().st_size < 4096:
                    continue
                candidates.append(item)

    for cand in candidates:
        try:
            with open(cand, "rb") as f:
                hdr = f.read(4)
            if hdr not in {
                b"\xcf\xfa\xed\xfe",
                b"\xfe\xed\xfa\xcf",
                b"\xca\xfe\xba\xbe",
                b"\xbe\xba\xfe\xca",
                b"\xca\xfe\xba\xbf",
                b"\xbf\xba\xfe\xca",
            }:
                continue
            for sl in inspect_macho_file(cand):
                u = normalize_uuid(sl.get("uuid"))
                if u:
                    index[u] = {
                        "path": str(cand),
                        "text_vmaddr": int(sl.get("text_vmaddr") or 0),
                        "arch": sl.get("arch", "arm64"),
                    }
        except OSError:
            continue
    return index


def _load_oso_fun_map(nm_tool: Path, obj_path: str) -> list[tuple[int, int, str, str]]:
    """Parse Mach-O N_OSO / N_FUN debug map entries via llvm-nm -pa -> [(start, end, sym_name, oso_path)]."""
    res = subprocess.run(
        [str(nm_tool), "-pa", obj_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if res.returncode != 0:
        return []
    entries: list[tuple[int, int, str, str]] = []
    cur_oso: str | None = None
    pending_fun: tuple[int, str] | None = None
    for line in res.stdout.splitlines():
        if " OSO " in line:
            cur_oso = line.split(" OSO ", 1)[1].strip()
            pending_fun = None
        elif " FUN " in line and cur_oso:
            left, right = line.split(" FUN ", 1)
            addr_tok = left.strip().split(" ", 1)[0]
            try:
                val = int(addr_tok, 16)
            except ValueError:
                continue
            sym_name = right.strip()
            if sym_name:
                pending_fun = (val, sym_name)
            elif pending_fun is not None:
                start_addr, fname = pending_fun
                entries.append((start_addr, start_addr + max(val, 1), fname, cur_oso))
                pending_fun = None
    return entries


def _load_obj_symbols(nm_tool: Path, oso_path: str) -> dict[str, int]:
    res = subprocess.run(
        [str(nm_tool), "--defined-only", oso_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    if res.returncode != 0:
        return {}
    out: dict[str, int] = {}
    for line in res.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3:
            try:
                out[parts[2]] = int(parts[0], 16)
            except ValueError:
                continue
    return out


def _batch_symbolize(symbolizer: Path, obj_path: str, addrs: list[int]) -> list[dict[str, Any]]:
    if not addrs:
        return []
    hex_lines = "\n".join(f"0x{a:x}" for a in addrs) + "\n"
    res = subprocess.run(
        [
            str(symbolizer),
            "--output-style=JSON",
            "--demangle",
            "--inlining=false",
            f"--obj={obj_path}",
        ],
        input=hex_lines,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if res.returncode != 0:
        return [{"symbol": None, "file": None, "line": None} for _ in addrs]
    parsed: list[dict[str, Any]] = []
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            syms = obj.get("Symbol", [])
            if syms:
                s0 = syms[0]
                fname = s0.get("FunctionName") or None
                src = s0.get("FileName") or None
                lineno = s0.get("Line") or None
                if fname == "??":
                    fname = None
                if src == "??":
                    src = None
                if not lineno:
                    lineno = None
                parsed.append({"symbol": fname, "file": src, "line": lineno})
            else:
                parsed.append({"symbol": None, "file": None, "line": None})
        except json.JSONDecodeError:
            parsed.append({"symbol": None, "file": None, "line": None})
    while len(parsed) < len(addrs):
        parsed.append({"symbol": None, "file": None, "line": None})

    # Fallback: resolve Mach-O N_OSO -> .o DWARF line info when no .dSYM was generated
    missing_indices = [i for i, p in enumerate(parsed) if not p.get("file") or not p.get("line")]
    if missing_indices:
        nm_tool = find_llvm_tool("llvm-nm.exe")
        if nm_tool and nm_tool.exists():
            oso_map = _load_oso_fun_map(nm_tool, obj_path)
            if oso_map:
                obj_sym_cache: dict[str, dict[str, int]] = {}
                oso_queries: dict[str, list[tuple[int, int]]] = {}
                for idx in missing_indices:
                    qaddr = addrs[idx]
                    for start_a, end_a, raw_sym, oso_p in oso_map:
                        if start_a <= qaddr < end_a and Path(oso_p).is_file():
                            if oso_p not in obj_sym_cache:
                                obj_sym_cache[oso_p] = _load_obj_symbols(nm_tool, oso_p)
                            base_in_o = obj_sym_cache[oso_p].get(raw_sym)
                            if base_in_o is not None:
                                oso_queries.setdefault(oso_p, []).append((idx, base_in_o + (qaddr - start_a)))
                            break
                for oso_p, qitems in oso_queries.items():
                    sub_res = _batch_symbolize(symbolizer, oso_p, [a for _, a in qitems])
                    for (orig_idx, _), sr in zip(qitems, sub_res):
                        if sr.get("file"):
                            parsed[orig_idx]["file"] = sr["file"]
                        if sr.get("line"):
                            parsed[orig_idx]["line"] = sr["line"]
                        if sr.get("symbol") and not parsed[orig_idx].get("symbol"):
                            parsed[orig_idx]["symbol"] = sr["symbol"]
    return parsed


def symbolicate_ips(
    ips_path: Path,
    symbol_paths: list[Path] | None = None,
    symbolizer_path: Path | None = None,
    all_threads: bool = False,
) -> dict[str, Any]:
    report = parse_ips_file(ips_path)
    sym_tool = symbolizer_path or find_llvm_tool("llvm-symbolizer.exe")
    sym_index = index_symbol_binaries(symbol_paths or [])

    used_images = report.get("used_images", [])
    threads = report.get("threads", [])
    faulting_idx = report.get("faulting_thread")

    if report["is_jetsam"]:
        return {
            "file": report["file"],
            "name": report["name"],
            "is_jetsam": True,
            "bug_type": report["bug_type"],
            "timestamp": report["timestamp"],
            "largest_process": report["largest_process"],
            "memory_status": report["memory_status"],
            "matched_symbols": [],
            "threads": [],
            "text_summary": (
                f"[Jetsam OOM] {report['name']} | largestProcess={report['largest_process']} | "
                f"memoryStatus={json.dumps(report['memory_status'], ensure_ascii=False)}"
            ),
        }

    # Pick threads to symbolicate (default: faulting thread first)
    target_thread_indices: list[int] = []
    if all_threads:
        target_thread_indices = list(range(len(threads)))
    elif isinstance(faulting_idx, int) and 0 <= faulting_idx < len(threads):
        target_thread_indices = [faulting_idx]
    elif threads:
        target_thread_indices = [0]

    # Collect per-object queries for batch llvm-symbolizer execution
    queries_by_obj: dict[str, list[tuple[int, int, int]]] = {}  # obj_path -> [(t_idx, f_idx, query_addr)]
    matched_images: list[dict[str, Any]] = []
    seen_matched: set[str] = set()

    for t_idx in target_thread_indices:
        frames = threads[t_idx].get("frames", [])
        for f_idx, fr in enumerate(frames):
            img_idx = fr.get("imageIndex")
            if img_idx is None or not (0 <= img_idx < len(used_images)):
                continue
            img = used_images[img_idx]
            img_uuid = normalize_uuid(img.get("uuid"))
            if img_uuid not in sym_index:
                continue
            entry = sym_index[img_uuid]
            if img_uuid not in seen_matched:
                seen_matched.add(img_uuid)
                matched_images.append(
                    {
                        "image_name": img.get("name"),
                        "uuid": img.get("uuid"),
                        "local_binary": entry["path"],
                        "text_vmaddr": hex(entry["text_vmaddr"]),
                    }
                )
            rel_off = fr.get("imageOffset")
            if rel_off is None:
                continue
            query_addr = int(entry["text_vmaddr"]) + int(rel_off)
            queries_by_obj.setdefault(entry["path"], []).append((t_idx, f_idx, query_addr))

    resolved_map: dict[tuple[int, int], dict[str, Any]] = {}
    if sym_tool and sym_tool.exists():
        for obj_path, items in queries_by_obj.items():
            addrs = [a for _, _, a in items]
            results = _batch_symbolize(sym_tool, obj_path, addrs)
            for (t_idx, f_idx, _addr), res in zip(items, results):
                resolved_map[(t_idx, f_idx)] = res

    formatted_threads: list[dict[str, Any]] = []
    summary_lines: list[str] = [
        f"Crash: {report['name']} | App: {report['app_name']} ({report['bundle_id']}) | OS: {report['os_version']}",
        f"Exception: {report['exception'].get('type')} / {report['exception'].get('signal')} ({report['exception'].get('subtype', '')})",
    ]
    if report["termination"]:
        summary_lines.append(
            f"Termination: {report['termination'].get('namespace')} code={report['termination'].get('code')} "
            f"indicator={report['termination'].get('indicator', '')}"
        )

    for t_idx in target_thread_indices:
        th = threads[t_idx]
        t_name = th.get("name") or th.get("queue") or f"Thread {t_idx}"
        is_fault = t_idx == faulting_idx
        summary_lines.append(f"\n--- Thread {t_idx} ({t_name}){' [CRASHED]' if is_fault else ''} ---")
        out_frames: list[dict[str, Any]] = []
        for f_idx, fr in enumerate(th.get("frames", [])):
            img_idx = fr.get("imageIndex")
            img_name = used_images[img_idx].get("name", "?") if (img_idx is not None and 0 <= img_idx < len(used_images)) else "?"
            img_off = fr.get("imageOffset", 0)
            sym_res = resolved_map.get((t_idx, f_idx), {})
            symbol = sym_res.get("symbol") or fr.get("symbol") or f"+0x{img_off:x}"
            src_file = sym_res.get("file") or fr.get("sourceFile")
            src_line = sym_res.get("line") or fr.get("sourceLine")
            loc = f" ({src_file}:{src_line})" if src_file and src_line else ""
            summary_lines.append(f"  #{f_idx:<2d} {img_name:<24s} {symbol}{loc}")
            out_frames.append(
                {
                    "index": f_idx,
                    "image": img_name,
                    "image_offset": img_off,
                    "symbol": symbol,
                    "source_file": src_file,
                    "source_line": src_line,
                }
            )
        formatted_threads.append(
            {
                "thread_index": t_idx,
                "name": t_name,
                "triggered": is_fault,
                "frames": out_frames,
            }
        )

    return {
        "file": report["file"],
        "name": report["name"],
        "is_jetsam": False,
        "bug_type": report["bug_type"],
        "app_name": report["app_name"],
        "bundle_id": report["bundle_id"],
        "timestamp": report["timestamp"],
        "os_version": report["os_version"],
        "pid": report["pid"],
        "exception": report["exception"],
        "termination": report["termination"],
        "faulting_thread": faulting_idx,
        "symbolizer": str(sym_tool) if sym_tool else None,
        "matched_symbols": matched_images,
        "threads": formatted_threads,
        "text_summary": "\n".join(summary_lines),
    }
