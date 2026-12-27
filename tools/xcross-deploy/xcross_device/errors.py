"""Unified exit codes, exceptions, and JSON envelope helpers for XCodeCross Device Bridge."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any


class ExitCode:
    OK = 0
    GENERAL_ERROR = 1
    NO_DEVICE = 10
    DRIVER_AMDS_ERROR = 11
    PAIR_OR_DEVMODE_ERROR = 12
    SIGNING_ERROR = 13
    DDI_OR_TUNNEL_ERROR = 14
    APP_CRASHED = 20


class XCrossDeviceError(Exception):
    def __init__(
        self,
        message: str,
        code: int = ExitCode.GENERAL_ERROR,
        hint: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "exit_code": self.code,
            "error": self.message,
        }
        if self.hint:
            payload["hint"] = self.hint
        if self.details:
            payload["details"] = self.details
        return payload


@dataclass
class CommandResult:
    ok: bool
    command: str
    data: Any
    exit_code: int = ExitCode.OK
    warnings: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": self.ok,
            "command": self.command,
            "exit_code": self.exit_code,
            "data": self.data,
        }
        if self.warnings:
            out["warnings"] = self.warnings
        return out


def emit_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def emit_error(err: XCrossDeviceError, as_json: bool) -> int:
    if as_json:
        emit_json(err.to_dict())
    else:
        print(f"[FAIL][code={err.code}] {err.message}", file=sys.stderr)
        if err.hint:
            print(f"[HINT] {err.hint}", file=sys.stderr)
    return err.code
