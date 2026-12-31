"""Offline tests against the checked-out XCodeCross API; never open a USB session."""
import contextlib
import inspect
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

EXT = Path(__file__).resolve().parents[1]
ROOT = EXT.parents[1]
sys.path.insert(0, str(EXT / "adapter"))
sys.path.insert(0, str(ROOT / "tools/xcross-deploy"))

import bridge
from xcross_device import debug_build, debug_package, lldb_bridge, native_lldb, session


class CheckoutTests(unittest.TestCase):
    def test_adapter_contract(self):
        # Fail here after an upstream API change instead of patching upstream.
        for fn, args, kwargs in (
            (lldb_bridge.debug_bridge, ("usb",), {"host": "127.0.0.1"}),
            (lldb_bridge._debug_pid, (None, "org.example.game", []), {}),
            (session.app_debug_status, ("org.example.game", "usb"), {}),
            (debug_package.validate_symbols, (Path("Game"), None), {}),
            (debug_build.make_symbols, (Path("Game"), Path("Game.dSYM"), None), {}),
        ):
            inspect.signature(fn).bind(*args, **kwargs)
        spec = native_lldb.DebugTarget(binary=Path("Game"), dwarf=None,
                                       device_support=None, source_map={})
        self.assertIn("platform select remote-ios", spec.setup())
        self.assertIn("--line 7", native_lldb.breakpoint_command("Play.cpp:7"))
        self.assertIn("--name", native_lldb.breakpoint_command("FEngineLoop::Tick"))
        self.assertIn(" ", native_lldb._quote(Path("Test Project")))


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.cfg = dict(xcrossRoot=str(ROOT), action="session", request="attach",
                        udid="usb", bundleId="org.example.game", launchArgs=["-log"])
        self.app = dict(installed=True, path="/Applications/Game.app", executable="Game",
                        get_task_allow=True)
        self.enterContext(patch.dict(sys.modules, {"pymobiledevice3": SimpleNamespace()}))
        self.enterContext(patch.object(lldb_bridge, "select_usb", AsyncMock(return_value="usb")))
        self.enterContext(patch.object(session, "app_debug_status", AsyncMock(return_value=self.app)))
        self.enterContext(patch.object(bridge, "emit", self.events.append))
        self.enterContext(patch.object(bridge.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"detach\n"))))

        @contextlib.asynccontextmanager
        async def tunnel(udid, host):
            self.assertEqual((udid, host), ("usb", "127.0.0.1"))
            yield "provider", {"port": 12345}

        @contextlib.asynccontextmanager
        async def pid(*args):
            self.events.append(args)
            try:
                yield 101
            finally:
                self.events.append("closed")

        self.enterContext(patch.object(lldb_bridge, "debug_bridge", tunnel))
        self.enterContext(patch.object(lldb_bridge, "_debug_pid", pid))
        self.enterContext(patch.object(bridge, "running_pid", pid))

    async def test_attach_never_launches(self):
        await bridge.run(self.cfg)
        self.assertEqual(self.events, [
            ("provider", self.cfg["bundleId"]),
            dict(pid=101, port=12345, remote="/Applications/Game.app/Game"), "closed"
        ])

    async def test_launch_and_adapter_loss(self):
        self.cfg["request"] = "launch"
        bridge.sys.stdin.buffer = io.BytesIO(b"")
        with self.assertRaisesRegex(RuntimeError, "调试连接中断"):
            await bridge.run(self.cfg)
        self.assertEqual(self.events[0], ("provider", self.cfg["bundleId"], ["-log"]))
        self.assertEqual(self.events[-1], "closed")

    async def test_reject_non_debuggable_app_before_launch(self):
        self.app["get_task_allow"] = False
        with self.assertRaisesRegex(lldb_bridge.XCrossDeviceError, "get-task-allow"):
            await bridge.run(self.cfg)
        self.assertEqual(self.events, [])
