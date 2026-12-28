"""One-shot AI verification loop (redeploy + Run Bundle archive)."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import time
from pathlib import Path
from typing import Any

from .doctor import repo_root
from .errors import ExitCode, XCrossDeviceError
from .ipa_inspect import inspect_ipa_or_app
from .session import (
    capture_screenshot,
    checked_clean_target,
    collect_syslog,
    crash_list,
    crash_pull,
    get_device_info,
    install_app,
    kill_process,
    launch_app,
    sample_perf,
    sandbox_pull,
)
from .symbolizer import symbolicate_ips


def _default_run_dir(bundle_id: str) -> Path:
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_bid = bundle_id.replace("/", "_").replace(":", "_")
    return repo_root() / ".ultragamestudio" / "temp" / "device_runs" / f"run_{ts}_{safe_bid}"


async def run_redeploy_bundle(
    ipa_path: Path | None,
    bundle_id: str | None,
    udid: str | None = None,
    out_dir: Path | None = None,
    symbol_paths: list[Path] | None = None,
    duration: float = 8.0,
    screenshot_delay: float = 3.0,
    max_dim: int = 1280,
    clean: bool = False,
    skip_install: bool = False,
    verify: bool = True,
    pull_sandbox_path: str | None = "/Documents",
    collect_perf: bool = True,
    arguments: list[str] | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()

    # Determine bundle_id & executable name from IPA if provided
    exe_name: str | None = None
    if ipa_path and clean and not skip_install:
        # Bind the kill and uninstall operations to the same app before either can run.
        bundle_id, exe_name = checked_clean_target(ipa_path, bundle_id)
    elif ipa_path:
        ipa_info = inspect_ipa_or_app(ipa_path)
        if not bundle_id:
            bundle_id = ipa_info.get("bundle_id")
        exe_name = ipa_info.get("executable")
    if not bundle_id:
        raise XCrossDeviceError("必须提供 --bundle-id 或包含合法 Info.plist 的 --ipa", code=ExitCode.GENERAL_ERROR)

    run_dir = out_dir or _default_run_dir(bundle_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    shots_dir = run_dir / "screenshots"
    crashes_raw_dir = run_dir / "crashes_raw"
    crashes_sym_dir = run_dir / "crashes_symbolicated"
    app_logs_dir = run_dir / "app_logs"
    for d in (shots_dir, crashes_raw_dir, crashes_sym_dir, app_logs_dir):
        d.mkdir(parents=True, exist_ok=True)

    # 1. Device profile
    dev_info = await get_device_info(udid=udid)
    actual_udid = dev_info["udid"]
    (run_dir / "device_info.json").write_text(json.dumps(dev_info, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    # 2. Kill existing process
    kill_res: dict[str, Any] | None = None
    with contextlib.suppress(Exception):
        kill_res = await kill_process(bundle_id, udid=actual_udid)

    # 3. Install / replace IPA
    install_res: dict[str, Any] | None = None
    if ipa_path and not skip_install:
        install_res = await install_app(
            ipa_path, udid=actual_udid, verify=verify, clean=clean, expected_bundle_id=bundle_id,
        )

    # 4. Snapshot crash baseline before launch
    crashes_before: set[str] = set()
    with contextlib.suppress(Exception):
        crashes_before = set(await crash_list(udid=actual_udid))

    # 5. Start background syslog capture
    syslog_path = run_dir / "syslog.jsonl"
    proc_filter = exe_name or bundle_id.split(".")[-1]
    syslog_task = asyncio.create_task(
        collect_syslog(
            udid=actual_udid,
            process=proc_filter,
            duration=duration + 2.0,
            out_path=syslog_path,
            as_jsonl=True,
        )
    )

    # 6. Launch application
    launch_res = await launch_app(
        bundle_id=bundle_id,
        udid=actual_udid,
        arguments=arguments,
        env=env,
        kill_existing=True,
        console=False,
    )
    pid = launch_res.get("pid")

    # 7. Wait & capture screenshots + optional perf sampling
    screenshots: list[dict[str, Any]] = []
    perf_res: dict[str, Any] | None = None

    if screenshot_delay > 0:
        await asyncio.sleep(min(screenshot_delay, duration))

    with contextlib.suppress(Exception):
        shot1 = await capture_screenshot(
            out_path=shots_dir / "01_after_launch.png",
            udid=actual_udid,
            max_dim=max_dim,
        )
        screenshots.append(shot1)

    remaining = max(0.0, duration - screenshot_delay)
    if collect_perf and remaining >= 1.0:
        with contextlib.suppress(Exception):
            perf_res = await sample_perf(
                udid=actual_udid,
                pid=pid if isinstance(pid, int) and pid > 0 else None,
                process=proc_filter,
                duration=remaining,
                interval_ms=1000,
            )
    elif remaining > 0:
        await asyncio.sleep(remaining)

    with contextlib.suppress(Exception):
        shot2 = await capture_screenshot(
            out_path=shots_dir / "02_before_finish.png",
            udid=actual_udid,
            max_dim=max_dim,
        )
        screenshots.append(shot2)

    # Wait for syslog task to finish
    syslog_res: dict[str, Any] | None = None
    with contextlib.suppress(Exception):
        syslog_res = await syslog_task

    # 8. Pull sandbox app logs (best-effort)
    sandbox_res: dict[str, Any] | None = None
    if pull_sandbox_path:
        with contextlib.suppress(Exception):
            sandbox_res = await sandbox_pull(
                bundle_id=bundle_id,
                remote_path=pull_sandbox_path,
                local_dir=app_logs_dir,
                udid=actual_udid,
                documents_only=pull_sandbox_path.strip("/") == "Documents",
            )

    # 9. Diff crash reports & symbolicate new crashes
    crashes_after: set[str] = set()
    with contextlib.suppress(Exception):
        crashes_after = set(await crash_list(udid=actual_udid))
    new_crashes = sorted(crashes_after - crashes_before)

    # Keep crashes matching app name / bundle_id or JetsamEvent
    relevant_new = [
        c
        for c in new_crashes
        if proc_filter.lower() in c.lower()
        or bundle_id.lower() in c.lower()
        or "jetsam" in c.lower()
    ]
    symbolicated_reports: list[dict[str, Any]] = []
    if relevant_new:
        for rel in relevant_new:
            with contextlib.suppress(Exception):
                await crash_pull(out_dir=crashes_raw_dir, udid=actual_udid, entry=rel)
        for ips in sorted(crashes_raw_dir.rglob("*.ips")):
            try:
                sym = symbolicate_ips(ips, symbol_paths=symbol_paths or [])
                sym_txt = crashes_sym_dir / f"{ips.stem}.symbolicated.txt"
                sym_json = crashes_sym_dir / f"{ips.stem}.symbolicated.json"
                sym_txt.write_text(sym["text_summary"], encoding="utf-8")
                sym_json.write_text(json.dumps(sym, ensure_ascii=False, indent=2), encoding="utf-8")
                symbolicated_reports.append(
                    {
                        "raw": str(ips),
                        "text": str(sym_txt),
                        "json": str(sym_json),
                        "is_jetsam": sym["is_jetsam"],
                        "exception": sym.get("exception"),
                    }
                )
            except Exception:
                continue

    crashed = len(relevant_new) > 0
    result = {
        "status": "crashed" if crashed else "ok",
        "exit_code": ExitCode.APP_CRASHED if crashed else ExitCode.OK,
        "elapsed_sec": round(time.monotonic() - t0, 2),
        "run_dir": str(run_dir),
        "udid": actual_udid,
        "bundle_id": bundle_id,
        "pid": pid,
        "kill": kill_res,
        "install": install_res,
        "launch": launch_res,
        "syslog": {
            "path": str(syslog_path),
            "count": (syslog_res or {}).get("count", 0),
        },
        "perf": perf_res,
        "screenshots": screenshots,
        "sandbox_logs": sandbox_res,
        "new_crashes_all": new_crashes,
        "new_crashes_relevant": relevant_new,
        "crashes_symbolicated": symbolicated_reports,
    }
    (run_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return result
