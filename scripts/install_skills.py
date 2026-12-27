#!/usr/bin/env python3
r"""
XCodeCross Multi-Agent Skill Installer & Validator (Zero-Copy NTFS Junction)

Keeps `D:\XCodeCross\.agents\skills\xcodecross*` as the single source of truth
and mounts NTFS Directory Junctions into user-level AI agent skill directories
(Antigravity, Claude Code, Codex, Gemini CLI, generic ~/.agents/skills) so AI
agents can invoke XCodeCross from ANY project workspace on this machine.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

XCROSS_ROOT = Path(__file__).resolve().parents[1]
SKILLS_SRC_ROOT = XCROSS_ROOT / ".agents" / "skills"


def _detect_real_user_home() -> Path:
    cur = Path.home().resolve()
    # If HOME/USERPROFILE is redirected inside <real_home>\.ultragamestudio\..., recover <real_home>
    for parent in cur.parents:
        if parent.name == ".ultragamestudio":
            return parent.parent
    hd, hp = os.environ.get("HOMEDRIVE", ""), os.environ.get("HOMEPATH", "")
    if hd and hp:
        cand = Path(hd + hp).resolve()
        if cand.exists():
            return cand
    return cur


def default_agent_targets() -> dict[str, Path]:
    real_home = _detect_real_user_home()
    env_home = Path.home().resolve()
    targets: dict[str, Path] = {
        "agents": real_home / ".agents" / "skills",
        "claude": real_home / ".claude" / "skills",
        "codex": real_home / ".codex" / "skills",
        "antigravity": real_home / ".gemini" / "config" / "skills",
        "gemini": real_home / ".gemini" / "skills",
    }
    if env_home != real_home:
        targets["ugs-antigravity"] = env_home / ".gemini" / "config" / "skills"
        targets["ugs-gemini"] = env_home / ".gemini" / "skills"
    return targets


def discover_xcross_skills() -> list[Path]:
    if not SKILLS_SRC_ROOT.exists():
        return []
    return sorted(
        p for p in SKILLS_SRC_ROOT.iterdir()
        if p.is_dir() and p.name.startswith("xcodecross") and (p / "SKILL.md").exists()
    )


def validate_skill_md(skill_dir: Path) -> dict[str, Any]:
    md = skill_dir / "SKILL.md"
    text = md.read_text(encoding="utf-8")
    m = re.match(r"^---\s*\r?\n(.*?)\r?\n---\s*\r?\n", text, flags=re.DOTALL)
    errors: list[str] = []
    name = ""
    has_desc = False
    if not m:
        errors.append("Missing YAML frontmatter block")
    else:
        fm = m.group(1)
        nm = re.search(r"^name:\s*(.+?)\s*$", fm, flags=re.MULTILINE)
        if nm:
            name = nm.group(1).strip().strip("\"'")
            if name != skill_dir.name:
                errors.append(f"Frontmatter name '{name}' != dir '{skill_dir.name}'")
        else:
            errors.append("Missing 'name' in frontmatter")
        if re.search(r"^description:\s*\S+", fm, flags=re.MULTILINE):
            has_desc = True
        else:
            errors.append("Missing 'description' in frontmatter")
    return {
        "skill": skill_dir.name,
        "path": str(md),
        "lines": len(text.splitlines()),
        "name": name,
        "has_description": has_desc,
        "ok": len(errors) == 0,
        "errors": errors,
    }


def _is_junction_to(dst: Path, expected_src: Path) -> bool:
    if not dst.exists() and not dst.is_symlink():
        return False
    try:
        resolved = dst.resolve(strict=True)
        return resolved == expected_src.resolve(strict=True)
    except OSError:
        return False


def _create_junction(dst: Path, src: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(dst), str(src)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"mklink /J failed ({res.returncode}): {res.stdout} {res.stderr}")
    else:
        dst.symlink_to(src, target_is_directory=True)


def _remove_junction(dst: Path) -> None:
    if os.name == "nt":
        # rmdir removes a Windows NTFS junction safely without touching target contents
        res = subprocess.run(
            ["cmd", "/c", "rmdir", str(dst)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"rmdir junction failed ({res.returncode}): {res.stdout} {res.stderr}")
    else:
        dst.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="Install/validate XCodeCross skills across AI agents via NTFS Junction")
    parser.add_argument("action", nargs="?", choices=["install", "status", "uninstall"], default="install")
    parser.add_argument(
        "--targets",
        default="all",
        help="Comma-separated agent targets (agents,claude,codex,antigravity,gemini) or 'all'",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    skills = discover_xcross_skills()
    validations = [validate_skill_md(s) for s in skills]
    all_valid = all(v["ok"] for v in validations) and len(skills) > 0

    all_targets = default_agent_targets()
    if args.targets == "all":
        selected_targets = {
            k: v for k, v in all_targets.items() if v.parent.exists()
        }
    else:
        selected_targets = {}
        for name in [t.strip() for t in args.targets.split(",") if t.strip()]:
            if name not in all_targets:
                print(f"[FAIL] Unknown target '{name}'. Valid: {sorted(all_targets)}", file=sys.stderr)
                return 2
            selected_targets[name] = all_targets[name]

    mount_report: dict[str, list[dict[str, Any]]] = {}
    errors: list[str] = []

    for agent_name, base_dir in selected_targets.items():
        entries = []
        for src in skills:
            dst = base_dir / src.name
            linked = _is_junction_to(dst, src)
            if args.action == "status":
                entries.append({"skill": src.name, "dst": str(dst), "linked": linked})
            elif args.action == "install":
                if linked:
                    entries.append({"skill": src.name, "dst": str(dst), "status": "already_linked"})
                elif dst.exists() or dst.is_symlink():
                    msg = f"Conflict (non-matching path exists): {dst}"
                    errors.append(msg)
                    entries.append({"skill": src.name, "dst": str(dst), "status": "conflict", "error": msg})
                else:
                    if not args.dry_run:
                        _create_junction(dst, src)
                    entries.append({"skill": src.name, "dst": str(dst), "status": "dry_run" if args.dry_run else "linked"})
            elif args.action == "uninstall":
                if linked:
                    if not args.dry_run:
                        _remove_junction(dst)
                    entries.append({"skill": src.name, "dst": str(dst), "status": "dry_run_remove" if args.dry_run else "removed"})
                else:
                    entries.append({"skill": src.name, "dst": str(dst), "status": "not_linked"})
        mount_report[agent_name] = entries

    ok = all_valid and len(errors) == 0
    payload = {
        "ok": ok,
        "action": args.action,
        "source_root": str(SKILLS_SRC_ROOT),
        "skill_count": len(skills),
        "validations": validations,
        "targets": mount_report,
        "errors": errors,
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(f"[{'OK' if ok else 'FAIL'}] XCodeCross Skills ({args.action}): {len(skills)} skills from {SKILLS_SRC_ROOT}")
        for v in validations:
            mark = "OK" if v["ok"] else "ERR"
            print(f"  [{mark}] {v['skill']} ({v['lines']} lines)")
        for agent, items in mount_report.items():
            summary = ", ".join(f"{it['skill']}={it.get('status', it.get('linked'))}" for it in items)
            print(f"  -> {agent} ({selected_targets[agent]}): {summary}")
        for e in errors:
            print(f"  [ERROR] {e}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
