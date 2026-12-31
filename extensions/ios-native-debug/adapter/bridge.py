"""XCodeCross USB transport, running under the separate pymobiledevice3 Python."""
import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path


def emit(data):
    print(json.dumps(data, ensure_ascii=True), flush=True)


@asynccontextmanager
async def running_pid(provider, bundle):
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl

    async with DvtProvider(provider) as dvt, ProcessControl(dvt) as pc:
        pid = await pc.process_identifier_for_bundle_identifier(bundle)
        if not pid or pid <= 0:
            raise RuntimeError("应用未运行。请在设备上启动，或选择「启动或接管应用」。")
        if not await pc.is_debuggable(pid):
            raise RuntimeError("应用不允许调试，请检查开发签名。")
        yield int(pid)


async def run(cfg):
    sys.path.insert(0, str(Path(cfg["xcrossRoot"]) / "tools/xcross-deploy"))
    from xcross_device import lldb_bridge as usb
    from xcross_device.session import app_debug_status, list_apps, list_devices
    import pymobiledevice3  # noqa: F401

    if cfg["action"] == "devices":
        devices = await list_devices()
        return emit({"devices": [d for d in devices if d.get("connection_type") == "USB"]})
    udid = await usb.select_usb(cfg.get("udid"))
    if cfg["action"] == "apps":
        apps = await list_apps(udid)
        return emit({"apps": [{k: a.get(k) for k in ("name", "bundle_id", "get_task_allow")}
                              for a in apps if not a.get("is_placeholder")]})
    if cfg["action"] != "session":
        raise ValueError("Unknown USB action")
    bundle = cfg["bundleId"]
    app = await app_debug_status(bundle, udid)
    remote = usb.executable_path(app)
    async with usb.debug_bridge(udid, host="127.0.0.1") as (provider, meta):
        # Only launch permits starting a missing app. The upstream context resumes
        # a newly suspended process if our debugger fails before taking control.
        context = (running_pid(provider, bundle) if cfg["request"] == "attach" else
                   usb._debug_pid(provider, bundle, cfg.get("launchArgs") or []))
        async with context as pid:
            emit({"port": meta["port"], "pid": pid, "remote": remote})
            if (await asyncio.to_thread(sys.stdin.buffer.readline)).strip() != b"detach":
                raise RuntimeError("调试连接中断")


if __name__ == "__main__":
    try:
        asyncio.run(run(json.loads(sys.stdin.buffer.readline())))
    except Exception as exc:
        emit({"error": str(exc) or type(exc).__name__})
        sys.exit(1)
