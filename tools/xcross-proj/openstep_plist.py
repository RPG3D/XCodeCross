#!/usr/bin/env python3
"""
Pure-Python Recursive-Descent OpenStep ASCII Property List Parser.

Supports Apple Xcode project.pbxproj, .strings, and legacy ASCII plists,
with automatic fallback to Python stdlib plistlib for XML & Binary plists.
Handles:
  - // line comments and /* block comments */
  - Quoted strings with C / octal / \\Uxxxx escape sequences
  - Unquoted identifier strings
  - Dictionaries { k = v; ... }
  - Arrays ( a, b, ... )
  - Hex data literals <deadbeef ...>
"""

from __future__ import annotations

import plistlib
from pathlib import Path
from typing import Any


class OpenStepParseError(ValueError):
    pass


_UNQUOTED_STOP = set(' \t\r\n\f\v=;,(){}"<>')


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.n = len(text)
        self.pos = 0

    def _skip_ws_and_comments(self) -> None:
        t = self.text
        n = self.n
        while self.pos < n:
            ch = t[self.pos]
            if ch in " \t\r\n\f\v\ufeff":
                self.pos += 1
            elif ch == "/" and self.pos + 1 < n:
                nxt = t[self.pos + 1]
                if nxt == "/":
                    self.pos += 2
                    while self.pos < n and t[self.pos] != "\n":
                        self.pos += 1
                elif nxt == "*":
                    self.pos += 2
                    end = t.find("*/", self.pos)
                    if end < 0:
                        raise OpenStepParseError("Unterminated /* comment */")
                    self.pos = end + 2
                else:
                    break
            else:
                break

    def _peek(self) -> str:
        self._skip_ws_and_comments()
        if self.pos >= self.n:
            return ""
        return self.text[self.pos]

    def parse(self) -> Any:
        val = self._parse_value()
        self._skip_ws_and_comments()
        return val

    def _parse_value(self) -> Any:
        ch = self._peek()
        if not ch:
            raise OpenStepParseError(f"Unexpected EOF at offset {self.pos}")
        if ch == "{":
            return self._parse_dict()
        if ch == "(":
            return self._parse_array()
        if ch == "<":
            return self._parse_data()
        if ch == '"':
            return self._parse_quoted_string()
        return self._parse_unquoted_string()

    def _parse_dict(self) -> dict[str, Any]:
        assert self.text[self.pos] == "{"
        self.pos += 1
        out: dict[str, Any] = {}
        while True:
            ch = self._peek()
            if not ch:
                raise OpenStepParseError("Unterminated dictionary '{'")
            if ch == "}":
                self.pos += 1
                return out
            key = self._parse_quoted_string() if ch == '"' else self._parse_unquoted_string()
            sep = self._peek()
            if sep != "=":
                raise OpenStepParseError(f"Expected '=' after dict key {key!r} at offset {self.pos}, got {sep!r}")
            self.pos += 1
            val = self._parse_value()
            out[key] = val
            term = self._peek()
            if term == ";":
                self.pos += 1
            elif term == "}":
                continue
            else:
                raise OpenStepParseError(f"Expected ';' or '}}' after value for {key!r} at offset {self.pos}, got {term!r}")

    def _parse_array(self) -> list[Any]:
        assert self.text[self.pos] == "("
        self.pos += 1
        out: list[Any] = []
        while True:
            ch = self._peek()
            if not ch:
                raise OpenStepParseError("Unterminated array '('")
            if ch == ")":
                self.pos += 1
                return out
            out.append(self._parse_value())
            sep = self._peek()
            if sep == ",":
                self.pos += 1
            elif sep == ")":
                continue
            else:
                raise OpenStepParseError(f"Expected ',' or ')' in array at offset {self.pos}, got {sep!r}")

    def _parse_data(self) -> bytes:
        assert self.text[self.pos] == "<"
        self.pos += 1
        hex_chars: list[str] = []
        while self.pos < self.n:
            ch = self.text[self.pos]
            self.pos += 1
            if ch == ">":
                return bytes.fromhex("".join(hex_chars))
            if ch in " \t\r\n":
                continue
            hex_chars.append(ch)
        raise OpenStepParseError("Unterminated hex data '<...>'")

    def _parse_quoted_string(self) -> str:
        assert self.text[self.pos] == '"'
        self.pos += 1
        out: list[str] = []
        t = self.text
        n = self.n
        while self.pos < n:
            ch = t[self.pos]
            self.pos += 1
            if ch == '"':
                return "".join(out)
            if ch == "\\":
                if self.pos >= n:
                    raise OpenStepParseError("Unterminated escape in quoted string")
                esc = t[self.pos]
                self.pos += 1
                if esc == "n":
                    out.append("\n")
                elif esc == "r":
                    out.append("\r")
                elif esc == "t":
                    out.append("\t")
                elif esc == "a":
                    out.append("\a")
                elif esc == "b":
                    out.append("\b")
                elif esc == "f":
                    out.append("\f")
                elif esc == "v":
                    out.append("\v")
                elif esc in ('"', "'", "\\"):
                    out.append(esc)
                elif esc in ("U", "u") and self.pos + 4 <= n:
                    code = int(t[self.pos : self.pos + 4], 16)
                    self.pos += 4
                    out.append(chr(code))
                elif "0" <= esc <= "7":
                    oct_s = esc
                    for _ in range(2):
                        if self.pos < n and "0" <= t[self.pos] <= "7":
                            oct_s += t[self.pos]
                            self.pos += 1
                        else:
                            break
                    out.append(chr(int(oct_s, 8)))
                else:
                    out.append(esc)
            else:
                out.append(ch)
        raise OpenStepParseError("Unterminated quoted string")

    def _parse_unquoted_string(self) -> str:
        start = self.pos
        t = self.text
        n = self.n
        while self.pos < n:
            ch = t[self.pos]
            if ch in _UNQUOTED_STOP:
                break
            if ch == "/" and self.pos + 1 < n and t[self.pos + 1] in ("/", "*"):
                break
            self.pos += 1
        if self.pos == start:
            raise OpenStepParseError(f"Unexpected token {t[self.pos:self.pos+16]!r} at offset {self.pos}")
        return t[start : self.pos]


def loads_openstep(text: str) -> Any:
    return _Parser(text).parse()


def load_plist(path: Path) -> Any:
    """Load an Apple plist in any format: Binary (bplist00), XML, or OpenStep ASCII."""
    raw = path.read_bytes()
    if raw.startswith(b"bplist00"):
        return plistlib.loads(raw)
    stripped = raw.lstrip(b"\xef\xbb\xbf \t\r\n")
    if stripped.startswith(b"<?xml") or stripped.startswith(b"<plist"):
        return plistlib.loads(raw)
    text = raw.decode("utf-8", errors="replace")
    return loads_openstep(text)
