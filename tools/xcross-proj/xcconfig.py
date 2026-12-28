#!/usr/bin/env python3
"""
Apple Xcode .xcconfig Parser & Layered Build Settings Evaluator.

Supports:
  - #include "file.xcconfig" and #include? "optional.xcconfig"
  - Conditional build settings: KEY[sdk=iphoneos*][arch=arm64][config=Release] = VALUE
  - $(inherited) / ${inherited} chaining across SDK -> Project xcconfig -> Project config
    -> Target xcconfig -> Target config -> CLI overrides
  - Recursive $(VAR) / ${VAR} expansion with Xcode modifiers (:lower, :upper,
    :c99extidentifier, :rfc1034identifier, :dir, :file, :base, :suffix, :default=...)
"""

from __future__ import annotations

import fnmatch
import io
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_INCLUDE_RE = re.compile(r'^\s*#include(\?)?\s+["<]([^">]+)[">]\s*$')
_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*((?:\[[^\]]+\])*)\s*=\s*(.*?)\s*$")
_COND_RE = re.compile(r"\[([^=\]]+)=([^\]]+)\]")
_VAR_REF_RE = re.compile(r"\$\(([^()]+)\)|\$\{([^{}]+)\}")


@dataclass
class SettingEntry:
    key: str
    conditions: list[tuple[str, str]]  # [("sdk", "iphoneos*"), ("arch", "arm64")]
    value: Any  # str | list[str]

    def matches(self, ctx: dict[str, str]) -> bool:
        for cond_k, pattern in self.conditions:
            actual = ctx.get(cond_k.lower(), "")
            if not fnmatch.fnmatch(actual.lower(), pattern.lower()):
                return False
        return True

    def specificity(self) -> int:
        return len(self.conditions)


def _strip_inline_comment(line: str) -> str:
    """Strip // comments outside quotes (preserving URLs like http://...)."""
    in_quote: str | None = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_quote:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_quote = ch
            i += 1
            continue
        if ch == "/" and i + 1 < n and line[i + 1] == "/":
            # Preserve http:// or https://
            if i > 0 and line[i - 1] == ":":
                i += 2
                continue
            return line[:i]
        i += 1
    return line


def parse_xcconfig_file(path: Path, visited: set[Path] | None = None) -> list[SettingEntry]:
    """Parse an .xcconfig file recursively resolving #include and #include? directives."""
    resolved = path.resolve()
    seen = visited if visited is not None else set()
    if resolved in seen or not resolved.exists():
        return []
    seen.add(resolved)

    entries: list[SettingEntry] = []
    text = resolved.read_text(encoding="utf-8", errors="replace")
    # Handle backslash line continuations
    lines: list[str] = []
    buf = ""
    for raw_line in text.splitlines():
        clean = _strip_inline_comment(raw_line).rstrip()
        if clean.endswith("\\"):
            buf += clean[:-1] + " "
        else:
            lines.append(buf + clean)
            buf = ""
    if buf:
        lines.append(buf)

    for line in lines:
        s = line.strip()
        if not s:
            continue
        m_inc = _INCLUDE_RE.match(s)
        if m_inc:
            optional = bool(m_inc.group(1))
            rel = m_inc.group(2).strip()
            inc_path = (resolved.parent / rel)
            if not inc_path.exists():
                if optional:
                    continue
                raise FileNotFoundError(f"xcconfig #include not found: {rel} (from {resolved})")
            entries.extend(parse_xcconfig_file(inc_path, seen))
            continue

        m_as = _ASSIGN_RE.match(s)
        if m_as:
            key = m_as.group(1)
            cond_raw = m_as.group(2) or ""
            val = m_as.group(3).strip()
            if val.endswith(";"):
                val = val[:-1].rstrip()
            conds = [(cm.group(1).strip(), cm.group(2).strip()) for cm in _COND_RE.finditer(cond_raw)]
            entries.append(SettingEntry(key=key, conditions=conds, value=val))
    return entries


def entries_from_pbx_dict(raw_dict: dict[str, Any]) -> list[SettingEntry]:
    """Convert a PBX XCBuildConfiguration.buildSettings dictionary into SettingEntry items."""
    entries: list[SettingEntry] = []
    for raw_k, raw_v in raw_dict.items():
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*((?:\[[^\]]+\])*)$", str(raw_k).strip())
        if not m:
            continue
        key = m.group(1)
        conds = [(cm.group(1).strip(), cm.group(2).strip()) for cm in _COND_RE.finditer(m.group(2) or "")]
        entries.append(SettingEntry(key=key, conditions=conds, value=raw_v))
    return entries


def _path_words(text: str, scalar: bool) -> list[tuple[str, str]]:
    """Keep both the parsed argument and its spelling, including quotes."""
    stream = io.StringIO(text)
    lexer = shlex.shlex(stream, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    if scalar:
        # The caller already established a single argument. Remove inner
        # quotes and process escapes without splitting or folding spaces.
        lexer.whitespace = ""
    words = []
    start = 0
    try:
        for token in lexer:
            end = stream.tell()
            words.append((token, text[start:end].strip()))
            start = end
    except ValueError:
        return [(text, text)] if scalar else [(token, token) for token in text.split()]
    return words


def _normalize_to_str(val: Any) -> str:
    if isinstance(val, list):
        parts = []
        for item in val:
            s = str(item)
            if any(c.isspace() for c in s) and not (s.startswith('"') and s.endswith('"')):
                parts.append(f'"{s}"')
            else:
                parts.append(s)
        return " ".join(parts)
    if val is None:
        return ""
    return str(val)


def _apply_modifier(val: str, mod: str) -> str:
    if mod == "lower":
        return val.lower()
    if mod == "upper":
        return val.upper()
    if mod == "c99extidentifier":
        return re.sub(r"[^A-Za-z0-9_]", "_", val)
    if mod == "rfc1034identifier":
        return re.sub(r"[^A-Za-z0-9.-]", "-", val)
    if mod == "dir":
        return str(Path(val).parent).replace("\\", "/")
    if mod == "file":
        return Path(val).name
    if mod == "base":
        return Path(val).stem
    if mod == "suffix":
        return Path(val).suffix
    if mod.startswith("default="):
        return val if val else mod[len("default=") :]
    return val


class BuildSettingsResolver:
    """Evaluates layered Xcode build settings with $(inherited) & conditional predicates."""

    def __init__(self, layers: list[list[SettingEntry]], context: dict[str, str]) -> None:
        self.context = {k.lower(): v for k, v in context.items()}
        self.merged: dict[str, str] = {}
        self._arrays: set[str] = set()
        for layer in layers:
            self._apply_layer(layer)

    def _apply_layer(self, layer: list[SettingEntry]) -> None:
        # Group by key; within a single layer, unconditional entries apply first,
        # then more specific conditional entries override.
        by_key: dict[str, list[SettingEntry]] = {}
        for ent in layer:
            if ent.matches(self.context):
                by_key.setdefault(ent.key, []).append(ent)

        for key, items in by_key.items():
            items.sort(key=lambda e: e.specificity())
            for ent in items:
                prev = self.merged.get(key, "")
                cur_str = _normalize_to_str(ent.value)
                inherits = "$(inherited)" in cur_str or "${inherited}" in cur_str
                if inherits:
                    cur_str = cur_str.replace("$(inherited)", prev).replace("${inherited}", prev)
                self.merged[key] = cur_str.strip()
                if isinstance(ent.value, list):
                    self._arrays.add(key)
                elif not inherits:
                    self._arrays.discard(key)

    def get(self, key: str, default: str = "") -> str:
        if key not in self.merged:
            return default
        return self.expand(self.merged[key])

    def expand(self, text: str, _depth: int = 0) -> str:
        if _depth > 16 or ("$(" not in text and "${" not in text):
            return text

        def repl(m: re.Match[str]) -> str:
            expr = m.group(1) if m.group(1) is not None else m.group(2)
            parts = expr.split(":")
            var_name = parts[0].strip()
            mods = parts[1:]
            raw_val = self.merged.get(var_name)
            if raw_val is None:
                raw_val = os.environ.get(var_name, "")
            val = self.expand(raw_val, _depth + 1)
            for mod in mods:
                val = _apply_modifier(val, mod)
            return val

        expanded = _VAR_REF_RE.sub(repl, text)
        if expanded != text and ("$(" in expanded or "${" in expanded):
            return self.expand(expanded, _depth + 1)
        return expanded

    def as_list(self, key: str) -> list[str]:
        return self._list_tokens(key, key.endswith("_SEARCH_PATHS"), ())

    def _list_tokens(self, key: str, paths: bool, parents: tuple[str, ...], *, scalar: bool = False) -> list[str]:
        # A single $(PROJECT_DIR)/Core token can expand into a directory with
        # spaces. Preserve that boundary without changing ARCHS or flag lists.
        if key in parents:
            raise ValueError(f"Recursive search path setting: {key}")
        val = (self.merged.get(key, "") if paths else self.get(key, "")).strip()
        if not val:
            return []
        if paths:
            # Avoid shlex treating Windows separators as escapes. Keep Xcode's
            # backslash-escaped spaces and quoted strings intact.
            val = re.sub(r"""\\(?=[^\s"'])""", "/", val)
            # PBX scalar roots such as PROJECT_DIR may already have lost their
            # quotes. Keep one absolute path intact unless another path starts.
            if (
                parents and key not in self._arrays and not key.endswith("_PATHS")
                and re.match(r"^(?:[A-Za-z]:)?/", val)
                and not re.search(r"""\s+(?:(?:[A-Za-z]:)?/|\.{1,2}/|\$[({]|["'])""", val)
            ):
                scalar = True

            def inline_root(match: re.Match[str]) -> str:
                # A quoted root reused as $(ROOT)/Headers contributes one
                # directory without copying the setting's quotes into argv.
                name = (match[1] or match[2]).strip()
                if name in self.merged:
                    items = self._list_tokens(name, True, (*parents, key), scalar=True)
                    return items[0] if items else ""
                return match[0]

            tokens = []
            for token, spelling in _path_words(val, scalar):
                # Only a bare reference splices a list into the caller.
                ref = None if scalar else _VAR_REF_RE.fullmatch(spelling)
                name = (ref[1] or ref[2]).strip() if ref else ""
                if name in self.merged:
                    tokens.extend(self._list_tokens(name, True, (*parents, key)))
                else:
                    tokens.append(self.expand(_VAR_REF_RE.sub(inline_root, token)))
        else:
            try:
                tokens = shlex.split(val, posix=True)
            except ValueError:
                tokens = val.split()
        return [t for t in tokens if t and t != "$(inherited)" and t != "${inherited}"]

    def as_bool(self, key: str, default: bool = False) -> bool:
        val = self.get(key, "").strip().upper()
        if not val:
            return default
        return val in ("YES", "TRUE", "1")

    def snapshot(self) -> dict[str, str]:
        return {k: self.expand(v) for k, v in sorted(self.merged.items())}
