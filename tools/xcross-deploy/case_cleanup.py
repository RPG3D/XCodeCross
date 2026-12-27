#!/usr/bin/env python3
"""Archive screenshots/evidence for PASS cases, clean large per-case workspaces, and restore clean sources.

Default mode is dry-run; pass --apply to actually delete or restore.
Never deletes results/, logs/, tools/, engine trees, Unity installs, or other workers' directories.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import time
from datetime import datetime
from pathlib import Path, PurePosixPath

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

DEFAULT_LANES_ROOT = Path(r"E:\xcr-lanes")
DEFAULT_EVIDENCE_ROOT = Path(r"D:\XCodeCross\.ultragamestudio\tests\parallel_sim\evidence")
DEFAULT_ALT_RESULTS_ROOT = Path(r"D:\XCodeCross\.ultragamestudio\tests\parallel_sim")
DEFAULT_CASES_JSON = Path(r"D:\XCodeCross\.ultragamestudio\docs\dev\ios-sim-20-cases.json")
SLOTS_ROOT = Path(r"D:\XCodeCross\.ultragamestudio\temp\sim_slots")

WORKER_DIR_NAMES = {"A": "workerA", "B": "workerB", "C": "workerC", "D": "workerD"}
ALLOWED_SUBDIRS = (
    "cases", "projects", "xcode_exports", "unity_src", "unity_export",
    "build", "pack", "ipa", "stage", "stage_work", "repos", "sources",
)
PROTECTED_SUBDIRS = ("results", "logs", "tools")
FORBIDDEN_ROOTS = tuple(Path(p) for p in (
    r"D:\UE", r"E:\UnityEditors", r"E:\UnityInstallers",
    r"C:\Program Files", r"C:\Program Files (x86)", r"C:\ProgramData\Unity", r"C:\Windows",
    r"D:\XCodeCross\tools", r"D:\XCodeCross\bin", r"D:\XCodeCross\sdks",
    r"D:\XCodeCross\toolchain", r"D:\XCodeCross\samples", r"D:\XCodeCross\ue5-patch",
    r"D:\XCodeCross\templates",
))
REMOTE_WORKDIR_RE = re.compile(r"^/Users/[^/]+/Desktop/XCodeCross/lanes/lane[0-3]/[^/]+$")

UNITY_EXCLUDE_DIR_NAMES = ("Library", "Temp", "obj", "Logs", "Build", "Builds", "UserSettings", ".vs")
UE_EXCLUDE_DIR_NAMES = ("Intermediate", "Saved", "Binaries", "DerivedDataCache", ".git")


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def norm_worker(value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip()
    if v.lower().startswith("worker"):
        v = v[6:]
    return v.upper() if v.upper() in WORKER_DIR_NAMES else None


def worker_dir_name(worker_letter: str) -> str:
    return WORKER_DIR_NAMES[worker_letter.upper()]


def real_norm(p) -> str:
    return os.path.normcase(os.path.normpath(os.path.realpath(str(p))))


def long_path(p) -> str:
    s = os.path.abspath(str(p))
    if s.startswith("\\\\?\\"):
        return s
    if s.startswith("\\\\"):
        return "\\\\?\\UNC\\" + s.lstrip("\\")
    return "\\\\?\\" + s


def is_reparse(p: Path) -> bool:
    try:
        st = os.lstat(str(p))
    except OSError:
        return False
    if os.path.islink(str(p)):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _on_rm_error(func, path, _exc):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception:
        try:
            os.chmod(path, stat.S_IWRITE)
            os.remove(path)
        except Exception as exc:
            raise RuntimeError(f"failed to remove {path}: {exc}") from exc


def safe_rmtree(p: Path) -> None:
    if not p.exists():
        return
    if is_reparse(p):
        raise RuntimeError(f"refuse to delete symlink/junction target root: {p}")
    shutil.rmtree(long_path(p), onerror=_on_rm_error)
    if p.exists():
        raise RuntimeError(f"directory still exists after rmtree: {p}")


def safe_remove_file(p: Path) -> None:
    if not p.exists():
        return
    os.chmod(long_path(p), stat.S_IWRITE)
    os.remove(long_path(p))
    if p.exists():
        raise RuntimeError(f"file still exists after remove: {p}")


def dir_size_bytes(p: Path) -> tuple[int, int]:
    total = 0
    count = 0
    for root, dirs, files in os.walk(long_path(p)):
        dirs[:] = [d for d in dirs if not is_reparse(Path(root) / d)]
        for f in files:
            fp = Path(root) / f
            try:
                if not is_reparse(fp):
                    total += fp.stat().st_size
                    count += 1
            except OSError:
                pass
    return total, count


def atomic_write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    tmp.write_bytes(text.encode("utf-8"))
    for attempt in range(5):
        try:
            os.replace(str(tmp), str(path))
            return
        except OSError:
            if attempt == 4:
                raise
            time.sleep(0.4)


def copy_file_verified(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() == dst.resolve():
        return
    shutil.copy2(str(src), str(dst))
    if not dst.is_file() or dst.stat().st_size != src.stat().st_size:
        raise RuntimeError(f"copy verification failed: {src} -> {dst}")


def is_path_under(child: Path, parent: Path) -> bool:
    try:
        return os.path.commonpath([real_norm(child), real_norm(parent)]) == real_norm(parent)
    except ValueError:
        return False


def run_cmd(argv: list[str], timeout: int = 60) -> tuple[int, str, str]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run(
            argv, capture_output=True, timeout=timeout,
            creationflags=creationflags, shell=False,
        )
        out = p.stdout.decode("utf-8", errors="replace") if p.stdout else ""
        err = p.stderr.decode("utf-8", errors="replace") if p.stderr else ""
        return p.returncode, out, err
    except subprocess.TimeoutExpired as exc:
        return 124, "", f"timeout after {timeout}s: {exc}"
    except Exception as exc:
        return 1, "", str(exc)


def list_processes() -> list[tuple[int, str, str]]:
    rc, out, _ = run_cmd(["wmic", "process", "get", "ProcessId,Name,CommandLine", "/format:csv"], timeout=30)
    procs: list[tuple[int, str, str]] = []
    if rc == 0 and out.strip():
        lines = [ln for ln in out.splitlines() if ln.strip()]
        reader = csv.reader(lines)
        header = None
        for row in reader:
            if header is None:
                if "ProcessId" in row:
                    header = row
                continue
            if len(row) != len(header):
                continue
            rec = dict(zip(header, row))
            try:
                pid = int(rec.get("ProcessId", "0"))
            except ValueError:
                continue
            procs.append((pid, rec.get("Name", ""), rec.get("CommandLine", "") or ""))
        if procs:
            return procs
    ps_script = "Get-CimInstance Win32_Process | Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    rc, out, _ = run_cmd(
        ["powershell", "-NoProfile", "-Command", ps_script], timeout=30
    )
    if rc == 0 and out.strip():
        try:
            data = json.loads(out)
            if isinstance(data, dict):
                data = [data]
            for item in data:
                procs.append((int(item.get("ProcessId", 0)), item.get("Name") or "", item.get("CommandLine") or ""))
        except Exception:
            pass
    return procs


def norm_cmdline(s: str) -> str:
    return s.replace("\\\\?\\", "").replace("/", "\\").lower()


class CleanupEngine:
    def __init__(self, args):
        self.args = args
        self.lanes_root = Path(os.path.realpath(str(args.lanes_root)))
        self.evidence_root = Path(args.evidence_root)
        self.cases_json_path = Path(args.cases_json)
        self.cases_doc = self._load_cases_doc()
        self.cases_by_id = {c["id"]: c for c in self.cases_doc.get("cases", [])}
        self.ssh_host = args.ssh_host
        self.allow_alt_results = real_norm(self.lanes_root) == real_norm(DEFAULT_LANES_ROOT)

    def _load_cases_doc(self) -> dict:
        if not self.cases_json_path.is_file():
            raise RuntimeError(f"cases json missing: {self.cases_json_path}")
        return json.loads(self.cases_json_path.read_text(encoding="utf-8"))

    def validate_root_safety(self) -> None:
        lr = self.lanes_root
        if lr.parent == lr:
            raise RuntimeError(f"lanes_root must not be a drive root: {lr}")
        for forb in FORBIDDEN_ROOTS:
            fr = real_norm(forb)
            lrn = real_norm(lr)
            if lrn == fr or lrn.startswith(fr + os.sep):
                raise RuntimeError(f"lanes_root {lr} overlaps forbidden root {forb}")
        if lr.exists() and is_reparse(lr):
            raise RuntimeError(f"lanes_root is a reparse point/symlink: {lr}")

    def meta_for_case(self, case_id: str) -> dict:
        c = self.cases_by_id.get(case_id)
        if not c:
            raise RuntimeError(f"unknown case_id in cases json: {case_id}")
        cm = c.get("cleanup_and_restore") or {}
        owner = norm_worker(cm.get("owner_worker")) or self.default_owner_for_case(c)
        lane = cm.get("lane") or self.default_lane_for_worker(owner)
        return {"case": c, "cm": cm, "owner_worker": owner, "lane": lane}

    @staticmethod
    def default_owner_for_case(c: dict) -> str:
        fam = c.get("family")
        if fam == "UE4":
            return "B"
        if fam == "Unity":
            return "C"
        return "D" if c.get("id") == "UE5-07" else "A"

    @staticmethod
    def default_lane_for_worker(owner: str) -> str:
        return {"A": "lane0", "B": "lane1", "C": "lane2", "D": "lane3"}[owner]

    def worker_root(self, worker_letter: str) -> Path:
        wdir = worker_dir_name(worker_letter)
        wr = self.lanes_root / wdir
        if real_norm(wr.parent) != real_norm(self.lanes_root):
            raise RuntimeError(f"worker root escapes lanes_root: {wr}")
        if wr.exists() and is_reparse(wr):
            raise RuntimeError(f"worker_root is a reparse point/symlink: {wr}")
        return wr

    def find_results_dir(self, worker_letter: str, case_id: str) -> tuple[Path, str]:
        wr = self.worker_root(worker_letter)
        primary = wr / "results" / case_id
        if (primary / "case_summary.json").is_file():
            return primary, "worker_results"
        alt = DEFAULT_ALT_RESULTS_ROOT / case_id
        if (alt / "case_summary.json").is_file() and self.allow_alt_results:
            return alt, "alt_parallel_sim_results"
        return primary, "worker_results"

    def validate_delete_target(self, target: Path, worker_letter: str, case_id: str) -> None:
        wr = self.worker_root(worker_letter)
        t_real = real_norm(target)
        wr_real = real_norm(wr)
        if not is_path_under(target, wr) or real_norm(target.parent.parent) != wr_real:
            raise RuntimeError(f"target escapes <lanes_root>/<worker>/<sub> depth: {target}")
        sub = target.parent.name
        if sub not in ALLOWED_SUBDIRS:
            raise RuntimeError(f"subdirectory {sub!r} not in cleanup whitelist {ALLOWED_SUBDIRS}")
        if sub in PROTECTED_SUBDIRS:
            raise RuntimeError(f"refuse to touch protected subdir: {sub}")
        if target.name not in (case_id, case_id.lower()):
            raise RuntimeError(f"target leaf {target.name!r} != case_id {case_id!r}")
        for forb in FORBIDDEN_ROOTS:
            fr = real_norm(forb)
            if t_real == fr or t_real.startswith(fr + os.sep) or fr.startswith(t_real + os.sep):
                raise RuntimeError(f"target overlaps forbidden root: {target} vs {forb}")
        if target.exists() and is_reparse(target):
            raise RuntimeError(f"refuse to clean reparse point/symlink directory: {target}")

    def validate_loose_ipa(self, ipa_file: Path, worker_letter: str, case_id: str) -> None:
        wr = self.worker_root(worker_letter)
        if real_norm(ipa_file.parent.parent) != real_norm(wr):
            raise RuntimeError(f"loose IPA not at worker/<sub>/file.ipa depth: {ipa_file}")
        sub = ipa_file.parent.name
        if sub not in ALLOWED_SUBDIRS or sub in PROTECTED_SUBDIRS:
            raise RuntimeError(f"loose IPA parent subdir not allowed: {ipa_file}")
        if not ipa_file.name.lower().endswith(".ipa"):
            raise RuntimeError(f"not an .ipa file: {ipa_file}")
        stem = ipa_file.stem.lower()
        c1 = case_id.lower()
        c2 = case_id.replace("-", "").lower()
        if not (stem.startswith(c1) or stem.startswith(c2)):
            raise RuntimeError(f"loose IPA name {ipa_file.name} does not start with case id")
        if is_reparse(ipa_file) or not ipa_file.is_file():
            raise RuntimeError(f"loose IPA is not a regular file or is reparse point: {ipa_file}")

    def build_delete_plan(self, worker_letter: str, case_id: str) -> tuple[list[Path], list[Path]]:
        wr = self.worker_root(worker_letter)
        dir_targets: list[Path] = []
        file_targets: list[Path] = []
        seen = set()
        for sub in ALLOWED_SUBDIRS:
            for leaf in (case_id, case_id.lower()):
                t = wr / sub / leaf
                key = real_norm(t)
                if key in seen:
                    continue
                if t.exists():
                    self.validate_delete_target(t, worker_letter, case_id)
                    dir_targets.append(t)
                    seen.add(key)
        for sub in ALLOWED_SUBDIRS:
            sdir = wr / sub
            if not sdir.is_dir() or is_reparse(sdir):
                continue
            for f in sorted(sdir.iterdir()):
                if f.suffix.lower() == ".ipa" and f.is_file():
                    stem = f.stem.lower()
                    if stem.startswith(case_id.lower()) or stem.startswith(case_id.replace("-", "").lower()):
                        self.validate_loose_ipa(f, worker_letter, case_id)
                        file_targets.append(f)
        return dir_targets, file_targets

    @staticmethod
    def _status_is_pass(val) -> bool:
        if not isinstance(val, str) or not val.strip():
            return False
        s = val.strip().lower()
        if any(bad in s for bad in ("fail", "block", "partial", "not_run", "skip")):
            return False
        return "pass" in s or s == "ok"

    def evaluate_gates(self, worker_letter: str, case_id: str) -> dict:
        reasons: list[str] = []
        meta = self.meta_for_case(case_id)
        owner = meta["owner_worker"]
        if worker_letter != owner:
            reasons.append(f"WORKER_MISMATCH: {case_id} belongs to Worker {owner}, not Worker {worker_letter}")
        results_dir, source_kind = self.find_results_dir(worker_letter, case_id)
        summary_path = results_dir / "case_summary.json"
        summary = None
        if not summary_path.is_file():
            reasons.append(f"MISSING_SUMMARY: {summary_path} does not exist")
        else:
            try:
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            except Exception as exc:
                reasons.append(f"SUMMARY_INVALID_JSON: {exc}")
        if summary is None:
            return {"ok": False, "reasons": reasons, "results_dir": results_dir, "summary": None,
                    "source_kind": source_kind, "meta": meta, "run_records": []}

        scid = summary.get("case_id")
        if scid is not None and str(scid) != case_id:
            reasons.append(f"CASE_ID_MISMATCH: summary case_id={scid!r} != {case_id!r}")

        fs = summary.get("final_status")
        fs_u = str(fs).strip().upper() if fs is not None else ""
        smoke_only_requested = False
        if fs_u:
            if any(bad in fs_u for bad in ("FAIL", "BLOCK", "PARTIAL")):
                reasons.append(f"FINAL_STATUS_NOT_PASS: final_status={fs}")
            elif fs_u in ("SOAK_PASS", "PASS"):
                pass
            elif "SMOKE" in fs_u:
                smoke_only_requested = True
            else:
                reasons.append(f"FINAL_STATUS_UNKNOWN: final_status={fs!r}")

        smoke_val = summary.get("smoke_status")
        if smoke_val is not None and not self._status_is_pass(smoke_val):
            reasons.append(f"SMOKE_STATUS_NOT_PASS: smoke_status={smoke_val!r}")

        soak_val = summary.get("soak_status")
        if soak_val is None:
            soak_val = summary.get("soak_120min_status")
        soak_pass = self._status_is_pass(soak_val)
        soak_final_pass = fs_u in ("SOAK_PASS", "PASS")
        if soak_val is not None and not soak_pass:
            reasons.append(f"SOAK_STATUS_NOT_PASS: {soak_val!r}")

        has_soak_pass = soak_pass or soak_final_pass
        if not has_soak_pass:
            if smoke_only_requested or self._status_is_pass(smoke_val):
                if not self.args.allow_smoke_only:
                    reasons.append("SMOKE_ONLY_NOT_CLEANABLE_BY_DEFAULT: Soak not PASS; pass --allow-smoke-only to override deliberately")
            else:
                reasons.append("SOAK_NOT_PASS: neither soak_status/soak_120min_status nor final_status indicates PASS")

        if summary.get("visual_verified_by_readmedia") is not True:
            reasons.append("VISUAL_NOT_VERIFIED: visual_verified_by_readmedia must be true (ReadMediaFile inspected)")

        run_records = self.collect_run_records(results_dir)
        pass_runs = [r for r in run_records if r["status"].upper() == "PASS"]
        if run_records and not pass_runs:
            reasons.append("NO_PASS_RUN_RESULT_JSON: run result.json files exist but none has status=PASS")

        tigervnc_png = summary.get("tigervnc_evidence_png")
        vnc_candidates: list[Path] = []
        for val in self._collect_summary_png_paths(summary):
            if val.is_file():
                vnc_candidates.append(val)
        if isinstance(tigervnc_png, str) and tigervnc_png.strip():
            tp = Path(tigervnc_png)
            if tp.is_file():
                if tp.with_name(tp.stem[:-3] + "_screen.png").is_file() and tp.stem.endswith("_pw"):
                    sib = tp.with_name(tp.stem[:-3] + "_screen.png")
                    if sib not in vnc_candidates:
                        vnc_candidates.append(sib)
            elif not (results_dir / "screenshots_kept" / tp.name).is_file():
                if not self.args.allow_missing_vnc_shot:
                    reasons.append(f"TIGERVNC_SHOT_MISSING: tigervnc_evidence_png={tigervnc_png} not found on disk")
        else:
            if not self.args.allow_missing_vnc_shot:
                reasons.append("TIGERVNC_SHOT_FIELD_MISSING: set tigervnc_evidence_png (or pass --allow-missing-vnc-shot)")
        unique_vnc: list[Path] = []
        seen_v = set()
        for p in vnc_candidates:
            rp = real_norm(p)
            if rp not in seen_v:
                unique_vnc.append(p)
                seen_v.add(rp)
        png_in_results = sum(1 for x in results_dir.rglob("*.png") if x.is_file()) if results_dir.is_dir() else 0
        if png_in_results + len(unique_vnc) < 1:
            reasons.append("NO_SCREENSHOTS_TO_KEEP: no PNG found under results dir or in summary tigervnc evidence")

        return {
            "ok": not reasons, "reasons": reasons, "results_dir": results_dir,
            "summary_path": summary_path, "summary": summary, "source_kind": source_kind,
            "meta": meta, "run_records": run_records, "pass_runs": pass_runs,
            "vnc_pngs": unique_vnc,
        }

    @staticmethod
    def _collect_summary_png_paths(summary: dict) -> list[Path]:
        found: list[Path] = []

        def visit(v):
            if isinstance(v, str):
                if v.lower().endswith(".png"):
                    try:
                        p = Path(v)
                        if p.is_absolute():
                            found.append(p)
                    except Exception:
                        pass
            elif isinstance(v, list):
                for item in v:
                    visit(item)
            elif isinstance(v, dict):
                for item in v.values():
                    visit(item)

        visit(summary)
        return found

    def collect_run_records(self, results_dir: Path) -> list[dict]:
        records: list[dict] = []
        candidates: list[Path] = []
        if results_dir.is_dir():
            candidates.append(results_dir)
            for ch in sorted(results_dir.iterdir()):
                if ch.is_dir() and ch.name != "screenshots_kept":
                    candidates.append(ch)
        for d in candidates:
            rj = d / "result.json"
            tj = d / "telemetry.jsonl"
            if not rj.is_file() and not tj.is_file():
                continue
            rdata = {}
            if rj.is_file():
                try:
                    rdata = json.loads(rj.read_text(encoding="utf-8"))
                except Exception:
                    rdata = {}
            records.append({
                "dir": d, "result_json": rj if rj.is_file() else None,
                "telemetry": tj if tj.is_file() else None,
                "status": str(rdata.get("status", "") or ""),
                "work_dir": rdata.get("work_dir"),
                "run_id": rdata.get("run_id"),
                "bundle_id": rdata.get("bundle_id"),
                "lane": rdata.get("lane"),
                "udid": rdata.get("udid"),
            })
        return records

    def check_liveness(self, case_id: str, results_dir: Path, dir_targets: list[Path], run_records: list[dict]) -> list[str]:
        issues: list[str] = []
        if self.args.ignore_liveness:
            return ["IGNORED_BY_FLAG: --ignore-liveness was passed"]

        procs = list_processes()
        self_pid = os.getpid()
        parent_pid = os.getppid()
        filtered = []
        live_pids = set()
        for pid, name, cmd in procs:
            if pid in (self_pid, parent_pid) or pid <= 0:
                continue
            if (name or "").lower() in ("wmic.exe", "conhost.exe") and "case_cleanup" in (cmd or "").lower():
                continue
            if "case_cleanup.py" in (cmd or ""):
                continue
            filtered.append((pid, name or "", cmd or ""))
            live_pids.add(pid)

        for slot_name in ("slot0", "slot1"):
            owner_file = SLOTS_ROOT / slot_name / "owner.json"
            if owner_file.is_file():
                try:
                    o = json.loads(owner_file.read_text(encoding="utf-8"))
                    if str(o.get("case_id", "")).upper() == case_id.upper():
                        spid = int(o.get("pid_local", -1))
                        if spid in live_pids:
                            issues.append(f"SLOT_HELD: {slot_name} owner.json case_id={case_id} live pid_local={spid}")
                except Exception:
                    pass

        results_needle = norm_cmdline(str(results_dir))
        target_patterns = [
            (t, re.compile(re.escape(norm_cmdline(str(t))) + r"(?=$|[\s\"'/\\])"))
            for t in dir_targets
        ]

        runner_procs = []
        for pid, name, cmd in filtered:
            ncmd = norm_cmdline(cmd)
            is_runner = "xcross_parallel_sim" in ncmd
            if is_runner:
                runner_procs.append((pid, cmd))
            if results_needle in ncmd and is_runner:
                issues.append(f"RUNNER_ON_CASE_RESULTS: pid={pid} cmd={cmd[:220]}")
            for t, pat in target_patterns:
                if pat.search(ncmd):
                    nm = (name or "").lower()
                    if "python" in nm or is_runner or "unreal" in nm or "unity" in nm or "clang" in nm or "cook" in ncmd or "robocopy" in nm:
                        issues.append(f"PROCESS_REFERENCES_DELETE_TARGET: pid={pid} target={t} cmd={cmd[:220]}")
                        break

        if runner_procs:
            for r in run_records:
                tj = r["telemetry"]
                rj = r["result_json"]
                if tj and tj.is_file():
                    if rj is None or not rj.is_file():
                        age = time.time() - tj.stat().st_mtime
                        if age < 1800:
                            issues.append(f"RUN_WITHOUT_RESULT_JSON_RECENT_TELEMETRY: {r['dir']} age={int(age)}s")
                    elif tj.stat().st_mtime > rj.stat().st_mtime + 2:
                        issues.append(f"TELEMETRY_NEWER_THAN_RESULT: {r['dir']} (runner may still be writing)")
        return sorted(set(issues))

    def find_case_ipa_for_remote(self, summary: dict, dir_targets: list[Path]) -> Path | None:
        p = summary.get("ipa_path")
        if isinstance(p, str) and p.strip() and Path(p).is_file():
            return Path(p)
        found: list[Path] = []
        for t in dir_targets:
            if t.is_dir():
                found.extend(x for x in t.rglob("*.ipa") if x.is_file())
        if found:
            found.sort(key=lambda x: x.stat().st_size, reverse=True)
            return found[0]
        return None

    def remote_ipa_info(self, ipa: Path | None) -> dict:
        info = {"remote_shared_ipa": None, "remote_shared_ipa_verified": False, "ipa_sha256_16": None, "ipa_size_bytes": None}
        if ipa is None or not ipa.is_file():
            return info
        h = hashlib.sha256()
        with open(ipa, "rb") as f:
            for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
                h.update(chunk)
        size = ipa.stat().st_size
        d16 = h.hexdigest()[:16]
        info["ipa_sha256_16"] = d16
        info["ipa_size_bytes"] = size
        rc, home_out, _ = run_cmd(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", self.ssh_host, 'printf %s "$HOME"'], timeout=15
        )
        home = home_out.strip() if rc == 0 and home_out.strip() else "/Users/fengwei"
        remote_path = f"{home}/Desktop/XCodeCross/shared_ipa/{d16}.ipa"
        info["remote_shared_ipa"] = remote_path
        rc2, sz_out, _ = run_cmd(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", self.ssh_host, f"stat -f%z '{remote_path}' 2>/dev/null"],
            timeout=15,
        )
        if rc2 == 0 and sz_out.strip().isdigit() and int(sz_out.strip()) == size:
            info["remote_shared_ipa_verified"] = True
        return info

    def clean_mac_staging(self, run_records: list[dict], apply: bool) -> list[str]:
        actions: list[str] = []
        if not self.args.clean_mac_staging:
            return actions
        seen = set()
        for r in run_records:
            wd = r.get("work_dir")
            if not wd or not isinstance(wd, str) or wd in seen:
                continue
            seen.add(wd)
            rid = r.get("run_id")
            if not REMOTE_WORKDIR_RE.match(wd) or not rid or wd.rsplit("/", 1)[-1] != str(rid):
                actions.append(f"SKIP_UNSAFE_REMOTE_PATH: {wd}")
                continue
            if not apply:
                actions.append(f"DRY_RUN_RM_REMOTE: {wd}")
            else:
                rc, _out, err = run_cmd(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", self.ssh_host, f"rm -rf -- '{wd}'"], timeout=120)
                actions.append(f"RM_REMOTE rc={rc} {wd} {err[-120:] if rc != 0 else ''}")
        return actions

    def archive_evidence(self, case_id: str, gate: dict) -> dict:
        results_dir: Path = gate["results_dir"]
        summary: dict = json.loads(json.dumps(gate["summary"], ensure_ascii=False))
        kept_dir = results_dir / "screenshots_kept"
        central_dir = self.evidence_root / case_id
        central_shots = central_dir / "screenshots"
        central_runs = central_dir / "runs"

        archived_external: list[Path] = []
        orig_vnc = summary.get("tigervnc_evidence_png")
        orig_vnc_path = Path(orig_vnc) if isinstance(orig_vnc, str) and orig_vnc else None
        orig_vnc_in_results = orig_vnc_path is not None and is_path_under(orig_vnc_path, results_dir)

        for src in gate["vnc_pngs"]:
            if is_path_under(src, results_dir) and src.parent == kept_dir:
                dst = src
            else:
                dst = kept_dir / src.name
                if dst.exists() and dst.stat().st_size != src.stat().st_size:
                    dst = kept_dir / f"{src.parent.name}_{src.name}"
                copy_file_verified(src, dst)
            archived_external.append(dst)

        results_pngs: list[Path] = []
        for p in sorted(results_dir.rglob("*.png")):
            if p.is_file():
                results_pngs.append(p)
        all_available_pngs = set(results_pngs) | set(archived_external)
        if not all_available_pngs:
            raise RuntimeError(f"NO_SCREENSHOTS_TO_KEEP: zero PNG files available for {case_id}; aborting before any deletion")

        for p in results_pngs:
            rel = p.relative_to(results_dir)
            copy_file_verified(p, central_shots / rel)
        for p in archived_external:
            if not is_path_under(p, results_dir):
                copy_file_verified(p, central_shots / "vnc_external" / p.name)

        for r in gate["run_records"]:
            run_name = r["dir"].name if r["dir"] != results_dir else "_root"
            for key, fname in (("result_json", "result.json"), ("telemetry", "telemetry.jsonl")):
                fp = r[key]
                if fp and fp.is_file():
                    copy_file_verified(fp, central_runs / run_name / fname)
        fixes_md = results_dir / "fixes.md"
        if fixes_md.is_file():
            copy_file_verified(fixes_md, central_dir / "fixes.md")
        for extra_name in ("ue4_toolchain_bringup.md", "unity_sim_bringup_report.md", "lyra_engine_changes.md"):
            ep = results_dir.parent / extra_name
            if ep.is_file():
                copy_file_verified(ep, central_dir / extra_name)

        central_png_count = sum(1 for x in central_shots.rglob("*.png") if x.is_file() and x.stat().st_size > 0)
        if central_png_count < 1:
            raise RuntimeError(f"CENTRAL_ARCHIVE_HAS_NO_PNG: {central_shots}; aborting before deletion")

        new_vnc = orig_vnc
        if orig_vnc_path is not None:
            kept_match = next((k for k in archived_external if k.name == orig_vnc_path.name), None)
            must_redirect = (not orig_vnc_in_results) or (not orig_vnc_path.is_file())
            if must_redirect and kept_match is not None:
                if orig_vnc_in_results and not orig_vnc_path.is_file():
                    pass
                summary["tigervnc_evidence_png_before_cleanup"] = str(orig_vnc_path)
                new_vnc = str(kept_match)
                summary["tigervnc_evidence_png"] = new_vnc

        kept_paths = sorted({str(p) for p in archived_external if p.is_file()})
        summary["screenshots_kept_dir"] = str(kept_dir)
        summary["tigervnc_evidence_pngs_kept"] = kept_paths
        summary["full_screenshots_root"] = str(results_dir)
        summary["central_evidence_dir"] = str(central_dir)
        summary["central_screenshots_dir"] = str(central_shots)
        summary["central_png_count"] = central_png_count

        return {
            "summary": summary, "kept_dir": kept_dir, "central_dir": central_dir,
            "central_shots": central_shots, "central_png_count": central_png_count,
            "redirected_vnc": new_vnc != orig_vnc,
        }

    def last_pass_run_fields(self, gate: dict) -> dict:
        pr = gate.get("pass_runs") or []
        chosen = pr[-1] if pr else None
        if not chosen:
            return {}
        out = {}
        for k in ("bundle_id", "lane", "udid"):
            if chosen.get(k):
                out[f"last_pass_{k}"] = chosen[k]
        return out

    def clean_one(self, worker_letter: str, case_id: str) -> dict:
        self.validate_root_safety()
        gate = self.evaluate_gates(worker_letter, case_id)
        cid_disp = f"{worker_letter}/{case_id}"
        if not gate["ok"]:
            code = "REFUSED" if self.args.case else "SKIPPED_NOT_PASS"
            return {"case_id": case_id, "worker": worker_letter, "outcome": code, "reasons": gate["reasons"], "apply": bool(self.args.apply)}

        summary = gate["summary"]
        results_dir: Path = gate["results_dir"]
        dir_targets, file_targets = self.build_delete_plan(worker_letter, case_id)
        already_clean = summary.get("workspace_cleaned") is True and not dir_targets and not file_targets

        live_issues = self.check_liveness(case_id, results_dir, dir_targets, gate["run_records"])
        blocking_live = [x for x in live_issues if not x.startswith("IGNORED_BY_FLAG")]
        if blocking_live:
            return {"case_id": case_id, "worker": worker_letter, "outcome": "REFUSED_LIVENESS",
                    "reasons": blocking_live, "apply": bool(self.args.apply)}

        if already_clean:
            manifest_path = results_dir / "cleanup_manifest.json"
            prev_manifest = None
            if manifest_path.is_file():
                try:
                    loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        prev_manifest = loaded
                except Exception:
                    prev_manifest = None
            if prev_manifest is not None:
                out = dict(prev_manifest)
                out["already_clean"] = True
                out["apply"] = bool(self.args.apply)
                out["outcome"] = "DRY_RUN_OK" if not self.args.apply else "CLEANED"
                return out
            if not self.args.apply:
                return {
                    "case_id": case_id, "worker": worker_letter, "apply": False,
                    "already_clean": True, "outcome": "DRY_RUN_OK",
                    "dir_targets": [], "file_targets": [],
                    "estimated_freed_bytes": 0, "estimated_freed_mb": 0,
                    "results_dir_kept": str(results_dir),
                    "central_evidence_dir": str(self.evidence_root / case_id),
                }

        dir_bytes = sum(dir_size_bytes(t)[0] for t in dir_targets)
        file_bytes = sum(t.stat().st_size for t in file_targets)
        total_freed = dir_bytes + file_bytes

        plan_dict = {
            "case_id": case_id, "worker": worker_letter, "apply": bool(self.args.apply),
            "already_clean": already_clean,
            "dir_targets": [str(t) for t in dir_targets],
            "file_targets": [str(t) for t in file_targets],
            "estimated_freed_bytes": total_freed,
            "estimated_freed_mb": round(total_freed / 1048576, 2),
            "results_dir_kept": str(results_dir),
            "central_evidence_dir": str(self.evidence_root / case_id),
        }

        if not self.args.apply:
            arch_preview_pngs = sum(1 for p in results_dir.rglob("*.png") if p.is_file()) + len(gate["vnc_pngs"])
            plan_dict["outcome"] = "DRY_RUN_OK" if arch_preview_pngs else "DRY_RUN_WARN_NO_PNG"
            if not arch_preview_pngs:
                plan_dict["reasons"] = ["NO_SCREENSHOTS_TO_KEEP (apply would abort)"]
            return plan_dict

        for t in dir_targets:
            self.validate_delete_target(t, worker_letter, case_id)
        for f in file_targets:
            self.validate_loose_ipa(f, worker_letter, case_id)

        arch = self.archive_evidence(case_id, gate)
        live_issues2 = self.check_liveness(case_id, results_dir, dir_targets, gate["run_records"])
        blocking_live2 = [x for x in live_issues2 if not x.startswith("IGNORED_BY_FLAG")]
        if blocking_live2:
            raise RuntimeError(f"ABORT_BEFORE_DELETE liveness changed after archive: {blocking_live2}")

        pre_ipa = self.find_case_ipa_for_remote(gate["summary"], dir_targets)
        remote_info = self.remote_ipa_info(pre_ipa)

        deleted_dirs, deleted_files = [], []
        freed_actual = 0
        for t in dir_targets:
            self.validate_delete_target(t, worker_letter, case_id)
            sz, _cnt = dir_size_bytes(t)
            safe_rmtree(t)
            deleted_dirs.append(str(t))
            freed_actual += sz
        for f in file_targets:
            self.validate_loose_ipa(f, worker_letter, case_id)
            sz = f.stat().st_size
            safe_remove_file(f)
            deleted_files.append(str(f))
            freed_actual += sz

        mac_actions = self.clean_mac_staging(gate["run_records"], True)

        new_summary = arch["summary"]
        new_summary["workspace_cleaned"] = True
        new_summary["cleaned_at"] = now_str()
        new_summary["cleaned_by"] = "case_cleanup.py"
        new_summary["cleanup_scope"] = {
            "worker": worker_letter, "allowed_subdirs": list(ALLOWED_SUBDIRS),
            "leaf_name": case_id, "loose_ipa_prefix_match": True,
            "protected_subdirs_kept": list(PROTECTED_SUBDIRS),
            "ignore_liveness": bool(self.args.ignore_liveness),
            "allow_smoke_only": bool(self.args.allow_smoke_only),
        }
        new_summary["freed_bytes"] = freed_actual
        new_summary["freed_mb"] = round(freed_actual / 1048576, 2)
        new_summary["deleted_workspace_paths"] = deleted_dirs + deleted_files
        new_summary["central_png_count"] = arch["central_png_count"]
        new_summary.update(self.last_pass_run_fields(gate))
        if not new_summary.get("last_pass_bundle_id") and summary.get("bundle_id"):
            new_summary["last_pass_bundle_id"] = summary["bundle_id"]
        if not new_summary.get("last_pass_lane"):
            new_summary["last_pass_lane"] = summary.get("lane") or (gate.get("meta") or {}).get("lane")
        if not new_summary.get("last_pass_udid") and summary.get("udid"):
            new_summary["last_pass_udid"] = summary["udid"]
        if not remote_info.get("remote_shared_ipa") and summary.get("remote_shared_ipa"):
            remote_info = {k: summary.get(k) for k in ("remote_shared_ipa", "remote_shared_ipa_verified", "ipa_sha256_16", "ipa_size_bytes")}
        new_summary.update(remote_info)
        if mac_actions:
            new_summary["mac_staging_cleanup"] = mac_actions

        atomic_write_json(results_dir / "case_summary.json", new_summary)
        copy_file_verified(results_dir / "case_summary.json", arch["central_dir"] / "case_summary.json")

        manifest = dict(plan_dict)
        manifest.update({
            "outcome": "CLEANED",
            "cleaned_at": new_summary["cleaned_at"],
            "freed_bytes": freed_actual,
            "freed_mb": new_summary["freed_mb"],
            "deleted_dirs_done": deleted_dirs,
            "deleted_files_done": deleted_files,
            "central_png_count": arch["central_png_count"],
            "screenshots_kept_dir": str(arch["kept_dir"]),
            "central_evidence_dir": str(arch["central_dir"]),
            "remote_shared_ipa": remote_info.get("remote_shared_ipa"),
            "remote_shared_ipa_verified": remote_info.get("remote_shared_ipa_verified"),
            "last_pass_bundle_id": new_summary.get("last_pass_bundle_id"),
            "last_pass_lane": new_summary.get("last_pass_lane"),
            "last_pass_udid": new_summary.get("last_pass_udid"),
            "mac_staging_cleanup": mac_actions,
            "ignore_liveness": bool(self.args.ignore_liveness),
            "allow_smoke_only": bool(self.args.allow_smoke_only),
        })
        atomic_write_json(results_dir / "cleanup_manifest.json", manifest)
        atomic_write_json(arch["central_dir"] / "cleanup_manifest.json", manifest)
        return manifest

    def restore_one(self, worker_letter: str, case_id: str) -> dict:
        self.validate_root_safety()
        meta = self.meta_for_case(case_id)
        if meta["owner_worker"] != worker_letter:
            return {"case_id": case_id, "worker": worker_letter, "outcome": "REFUSED",
                    "reasons": [f"WORKER_MISMATCH: {case_id} owner is Worker {meta['owner_worker']}"], "apply": bool(self.args.apply)}
        cm = meta["cm"]
        c = meta["case"]
        osrc = c.get("official_source") or {}
        restore_kind = cm.get("restore_kind") or self.infer_restore_kind(c, osrc)
        wr = self.worker_root(worker_letter)
        results_dir = wr / "results" / case_id
        summary_path = results_dir / "case_summary.json"

        if restore_kind == "ue_local_copy":
            src = Path(cm.get("local_path") or osrc.get("local_path") or "")
            dst = wr / "cases" / case_id
            uproject_name = osrc.get("uproject_name")
            rename_to = osrc.get("rename_to_ascii_after_copy")
            excludes = UE_EXCLUDE_DIR_NAMES
            plan = {"restore_kind": restore_kind, "src": str(src), "dst": str(dst),
                    "uproject_name": uproject_name, "rename_to": rename_to}
        elif restore_kind == "unity_git":
            clone_url = cm.get("clone_url") or self.clone_url_from(osrc.get("url"))
            branch = cm.get("branch") or osrc.get("branch") or "main"
            subdir = cm.get("subdir") if cm.get("subdir") is not None else osrc.get("subdir", "")
            repo_dst = wr / "repos" / case_id
            dst = wr / "projects" / case_id
            proj_src = (repo_dst / subdir) if subdir else repo_dst
            excludes = UNITY_EXCLUDE_DIR_NAMES
            plan = {"restore_kind": restore_kind, "clone_url": clone_url, "branch": branch,
                    "subdir": subdir, "repo_dst": str(repo_dst), "proj_src": str(proj_src), "dst": str(dst)}
        elif restore_kind == "unity_tgz":
            tgz = Path(cm.get("local_path") or osrc.get("local_path") or "")
            dst = wr / "projects" / case_id
            plan = {"restore_kind": restore_kind, "tgz": str(tgz), "dst": str(dst)}
        else:
            return {"case_id": case_id, "worker": worker_letter, "outcome": "REFUSED",
                    "reasons": [f"UNKNOWN_RESTORE_KIND: {restore_kind!r}"], "apply": bool(self.args.apply)}

        dst = Path(plan["dst"])
        if dst.exists() and not is_reparse(dst) and any(dst.iterdir()):
            reasons = [f"DEST_NOT_EMPTY_REFUSE_OVERWRITE: {dst}"]
            return {"case_id": case_id, "worker": worker_letter, "outcome": "REFUSED", "reasons": reasons, "plan": plan, "apply": bool(self.args.apply)}
        if dst.exists() and is_reparse(dst):
            return {"case_id": case_id, "worker": worker_letter, "outcome": "REFUSED",
                    "reasons": [f"DEST_IS_REPARSE_POINT: {dst}"], "apply": bool(self.args.apply)}

        if not self.args.apply:
            plan["outcome"] = "DRY_RUN_RESTORE"
            plan["note"] = "add --apply to execute; after restore re-apply fixes recorded in results/<case_id>/fixes.md before rebuilding"
            return plan

        if restore_kind == "ue_local_copy":
            if not src.is_dir():
                raise RuntimeError(f"source project directory missing: {src}")
            rc = self.robocopy_copy(src, dst, [src / d for d in excludes])
            if rc > 7:
                raise RuntimeError(f"robocopy failed rc={rc} ({src} -> {dst})")
            if uproject_name and rename_to:
                old_up = dst / uproject_name
                new_up = dst / rename_to
                if old_up.is_file() and not new_up.exists():
                    old_up.rename(new_up)
            uprojects = list(dst.glob("*.uproject"))
            if not uprojects:
                raise RuntimeError(f"restore completed but no .uproject found in {dst}")
            plan["uproject_restored"] = str(uprojects[0])

        elif restore_kind == "unity_git":
            repo_dst = Path(plan["repo_dst"])
            if repo_dst.exists() and not any(repo_dst.iterdir()):
                pass
            elif repo_dst.exists() and (repo_dst / ".git").exists():
                plan["git_clone_skipped_existing_repo"] = True
            elif repo_dst.exists():
                raise RuntimeError(f"repo_dst exists and is non-empty without .git: {repo_dst}")
            if "git_clone_skipped_existing_repo" not in plan:
                if repo_dst.exists():
                    safe_rmtree(repo_dst)
                rc, out, err = run_cmd(
                    ["git", "clone", "--depth", "1", "--branch", str(branch), "--single-branch", str(clone_url), str(repo_dst)],
                    timeout=2400,
                )
                if rc != 0:
                    raise RuntimeError(f"git clone failed rc={rc}: {err[-500:] or out[-500:]}")
            proj_src = Path(plan["proj_src"])
            if not (proj_src / "Assets").is_dir() or not (proj_src / "ProjectSettings").is_dir():
                raise RuntimeError(f"Unity project root invalid (missing Assets or ProjectSettings): {proj_src}")
            excl = [proj_src / d for d in excludes]
            if proj_src.resolve() == repo_dst.resolve():
                excl.append(proj_src / ".git")
            rc = self.robocopy_copy(proj_src, dst, excl)
            if rc > 7:
                raise RuntimeError(f"robocopy failed rc={rc} ({proj_src} -> {dst})")
            if not (dst / "Assets").is_dir() or not (dst / "ProjectSettings").is_dir():
                raise RuntimeError(f"restored Unity project incomplete: {dst}")

        elif restore_kind == "unity_tgz":
            if not tgz.is_file():
                raise RuntimeError(f"template .tgz missing: {tgz}")
            self.extract_unity_tgz(tgz, dst)
            if not (dst / "Assets").is_dir() or not (dst / "ProjectSettings").is_dir():
                raise RuntimeError(f"restored tgz project incomplete: {dst}")

        summary = None
        if summary_path.is_file():
            try:
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            except Exception:
                summary = None
        if isinstance(summary, dict):
            summary["workspace_cleaned"] = False
            summary["restored_at"] = now_str()
            summary["restored_path"] = str(dst)
            atomic_write_json(summary_path, summary)
            cdir = self.evidence_root / case_id / "case_summary.json"
            if cdir.is_file():
                atomic_write_json(cdir, summary)

        plan["outcome"] = "RESTORED"
        plan["restored_at"] = now_str()
        plan["post_restore_reminder"] = (
            "This restored a clean official source snapshot. Re-apply ini/CVar/scene/code fixes from "
            f"{results_dir / 'fixes.md'} (and case_summary.json fixes_applied / ini_overrides) before UBT/Cook/export. "
            "IPA in IPA cache or remote shared_ipa (if still present) can also be reused for direct runner --remote-ipa tests without rebuild."
        )
        return plan

    @staticmethod
    def infer_restore_kind(c: dict, osrc: dict) -> str:
        fam = c.get("family")
        if fam in ("UE4", "UE5"):
            return "ue_local_copy"
        t = osrc.get("type")
        if t == "github_official_branch":
            return "unity_git"
        return "unity_tgz"

    @staticmethod
    def clone_url_from(url: str | None) -> str:
        if not url:
            raise RuntimeError("official_source.url missing for git clone restore")
        u = url.split("/tree/")[0].rstrip("/")
        return u if u.endswith(".git") else u + ".git"

    @staticmethod
    def robocopy_copy(src: Path, dst: Path, excl_paths: list[Path]) -> int:
        dst.parent.mkdir(parents=True, exist_ok=True)
        argv = ["robocopy", str(src), str(dst), "/E"]
        if excl_paths:
            argv += ["/XD", *[str(p) for p in excl_paths]]
        argv += ["/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/R:2", "/W:2"]
        rc, _out, err = run_cmd(argv, timeout=3600)
        if rc > 7 and err:
            print(f"[robocopy stderr] {err[-300:]}", file=sys.stderr)
        return rc

    @staticmethod
    def extract_unity_tgz(tgz: Path, dst: Path) -> None:
        with tarfile.open(str(tgz), "r:*") as tf:
            members = tf.getmembers()
            norm_names = []
            for m in members:
                n = m.name
                while n.startswith("./"):
                    n = n[2:]
                norm_names.append((m, n))
            prefix = "package/ProjectData~/"
            if not any(n.startswith(prefix) for _m, n in norm_names):
                alt = "ProjectData~/"
                if any(n.startswith(alt) for _m, n in norm_names):
                    prefix = alt
                else:
                    raise RuntimeError(f"tgz has no package/ProjectData~/ root: {tgz}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            for m, n in norm_names:
                if not n.startswith(prefix):
                    continue
                rel = n[len(prefix):]
                if not rel:
                    continue
                pp = PurePosixPath(rel)
                parts = pp.parts
                if not parts or any(part in ("..", "") for part in parts):
                    raise RuntimeError(f"unsafe tar member path: {m.name}")
                if parts[0].endswith(":") or rel.startswith(("/", "\\")):
                    raise RuntimeError(f"unsafe absolute tar member path: {m.name}")
                if parts[0] in ("Library", "Temp", "obj", "Logs", ".git"):
                    continue
                if not (m.isfile() or m.isdir()):
                    continue
                out_path = dst.joinpath(*parts)
                if m.isdir():
                    out_path.mkdir(parents=True, exist_ok=True)
                else:
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    src_f = tf.extractfile(m)
                    if src_f is None:
                        continue
                    with src_f, open(out_path, "wb") as wf:
                        shutil.copyfileobj(src_f, wf)


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Clean PASS case workspaces (keep screenshots/evidence) and restore clean sources. Default is dry-run.",
    )
    sel = ap.add_mutually_exclusive_group(required=True)
    sel.add_argument("--case", help="Case ID, e.g. UE5-02 / U3D-04 / UE5-07")
    sel.add_argument("--all-passed", action="store_true", help="Scan cases of --worker (or all with --all-workers); clean only PASS ones")

    ap.add_argument("--worker", help="Worker A/B/C/D (or workerA..workerD). Auto-derived from cases json for single --case.")
    ap.add_argument("--all-workers", action="store_true", help="With --all-passed: scan all 20 cases across all workers (use when all workers idle)")
    ap.add_argument("--apply", action="store_true", help="Actually execute deletion/restore (default is dry-run)")
    ap.add_argument("--restore", action="store_true", help="Restore clean official project source into worker dir instead of cleaning")

    ap.add_argument("--allow-smoke-only", action="store_true", help="Permit cleanup when Smoke PASS but Soak not PASS")
    ap.add_argument("--allow-missing-vnc-shot", action="store_true", help="Permit cleanup when tigervnc_evidence_png field/file is missing")
    ap.add_argument("--clean-mac-staging", action="store_true", help="Also delete this case's finished per-run work_dir on Mac (never touches shared_ipa cache)")
    ap.add_argument("--ignore-liveness", action="store_true", help="Emergency override: skip running-process/lock liveness refusal (recorded in manifest)")

    ap.add_argument("--lanes-root", type=Path, default=DEFAULT_LANES_ROOT)
    ap.add_argument("--evidence-root", type=Path, default=DEFAULT_EVIDENCE_ROOT)
    ap.add_argument("--cases-json", type=Path, default=DEFAULT_CASES_JSON)
    ap.add_argument("--ssh-host", default="macmini", help="SSH alias for Mac (default macmini)")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    if args.all_workers and args.case:
        print("[ERROR] --all-workers cannot be combined with --case", file=sys.stderr)
        return 2
    if args.all_workers and not args.all_passed:
        print("[ERROR] --all-workers is only valid with --all-passed", file=sys.stderr)
        return 2
    try:
        engine = CleanupEngine(args)
        engine.validate_root_safety()

        if args.case:
            case_id = args.case
            meta = engine.meta_for_case(case_id)
            w = norm_worker(args.worker) or meta["owner_worker"]
            if norm_worker(args.worker) and norm_worker(args.worker) != meta["owner_worker"]:
                print(json.dumps({"outcome": "REFUSED", "reasons": [f"--worker {w} does not own {case_id} (owner is {meta['owner_worker']})"]}, ensure_ascii=False, indent=2))
                return 2
            res = engine.restore_one(w, case_id) if args.restore else engine.clean_one(w, case_id)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            if res["outcome"] in ("REFUSED", "REFUSED_LIVENESS", "DRY_RUN_WARN_NO_PNG"):
                return 1
            return 0

        if not args.all_workers and not norm_worker(args.worker):
            print("[ERROR] --all-passed needs --worker A/B/C/D or --all-workers", file=sys.stderr)
            return 2
        if args.restore:
            print("[ERROR] --restore is only supported with an explicit --case (avoid bulk overwriting sources)", file=sys.stderr)
            return 2

        owners = ["A", "B", "C", "D"] if args.all_workers else [norm_worker(args.worker)]
        results = []
        had_error = False
        for w in owners:
            for c in engine.cases_doc.get("cases", []):
                cid = c["id"]
                cm = c.get("cleanup_and_restore") or {}
                cm_owner = norm_worker(cm.get("owner_worker")) or engine.default_owner_for_case(c)
                if cm_owner != w:
                    continue
                try:
                    r = engine.clean_one(w, cid)
                except Exception as exc:
                    r = {"case_id": cid, "worker": w, "outcome": "ERROR", "reasons": [str(exc)], "apply": bool(args.apply)}
                    had_error = True
                results.append(r)
                out = r["outcome"]
                if out in ("ERROR", "REFUSED_LIVENESS"):
                    had_error = True
                if out in ("ERROR", "REFUSED_LIVENESS") or (out == "CLEANED" and args.apply):
                    print(f"[{out}] worker={w} case={cid} freed_mb={r.get('freed_mb', '-')} reasons={r.get('reasons', [])}")

        summary_counts = {}
        for r in results:
            summary_counts[r["outcome"]] = summary_counts.get(r["outcome"], 0) + 1
        report = {
            "mode": "all_passed", "apply": bool(args.apply), "generated_at": now_str(),
            "summary_counts": summary_counts, "results": results,
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if had_error else 0
    except Exception as exc:
        print(json.dumps({"outcome": "ERROR", "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
