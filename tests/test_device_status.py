"""Offline device status and launch error tests. No USB or pymobiledevice3 needed."""

import datetime
import json
import plistlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools" / "xcross-deploy"))
from xcross_device import session
from xcross_device.errors import ExitCode, XCrossDeviceError


BUNDLE = "org.example.sample"
TEAM = "ABCDE12345"
FINAL = BUNDLE + "." + TEAM


def app(bid=FINAL, **overrides):
    return {
        "CFBundleIdentifier": bid,
        "CFBundleExecutable": "Example",
        "CFBundleVersion": "201",
        "Path": "/app/Example.app",
        "ProfileValidated": False,
        "Entitlements": {
            "application-identifier": TEAM + "." + bid,
            "com.apple.developer.team-identifier": TEAM,
            "get-task-allow": True,
        },
        **overrides,
    }


def profile(bid=FINAL, **overrides):
    return {
        "Entitlements": {"application-identifier": TEAM + "." + bid, "get-task-allow": True},
        "TeamIdentifier": [TEAM],
        "ExpirationDate": datetime.datetime(2099, 1, 2),
        "ProvisionedDevices": ["ABCD1234", "PRIVATE-DEVICE"],
        "DeveloperCertificates": [b"certificate-data"],
        **overrides,
    }


class DeviceError(Exception):
    error: SimpleNamespace


def dt_error(reason):
    inner = SimpleNamespace(domain="FBSOpenApplicationErrorDomain", code=3, user_info={"NSLocalizedFailureReason": reason})
    exc = DeviceError("launch failed")
    exc.error = SimpleNamespace(
        domain="com.apple.dt.deviceprocesscontrolservice", code=2,
        user_info={"NSLocalizedDescription": "Request denied", "NSUnderlyingError": inner, "opaque": "private"},
    )
    return exc


class LaunchErrors(unittest.TestCase):
    def test_install_limit_and_validation_are_separate(self):
        full = session._map_exception(RuntimeError("ApplicationVerificationFailed 0xe8008021"))
        self.assertEqual(full.code, ExitCode.SIGNING_ERROR)
        self.assertIn("名额", full.hint or "")
        for msg in ("0xE8008026", "Profile Needs Network Validation", "Requires Network Validation"):
            err = session._map_exception(dt_error(msg))
            self.assertEqual(err.code, ExitCode.SIGNING_ERROR)
            self.assertIn("联网", err.hint or "")
            self.assertIn("VPN 与设备管理", err.hint or "")
            self.assertIn("FBSOpenApplicationErrorDomain(3)", err.message)
            self.assertIn(msg, err.message)
            self.assertNotIn("private", err.message)

    def test_trust_is_not_always_pairing_or_the_cause(self):
        err = session._map_exception(dt_error("Security: its profile has not been explicitly trusted by the user"))
        self.assertIn("开发者", err.hint or "")
        self.assertNotIn("信任此电脑", err.hint or "")
        security = session._map_exception(dt_error("Security"))
        self.assertIn("签名", security.hint or "")
        self.assertIn("权限", security.hint or "")
        self.assertNotIn("未信任", security.message)
        locked = session._map_exception(dt_error("Security: device is locked"))
        self.assertIn("解锁", locked.hint or "")
        self.assertNotIn("签名", locked.hint or "")
        pairing = session._map_exception(ValueError("pairing dialog pending"))
        self.assertIn("信任此电脑", pairing.hint or "")

    def test_error_identity_and_cyclic_nserror(self):
        exc = XCrossDeviceError("caller-specific pairing message", code=ExitCode.APP_CRASHED)
        self.assertIs(session._map_exception(exc), exc)
        dtx = dt_error("DeviceLocked")
        dtx.error.user_info["NSUnderlyingError"].user_info["NSUnderlyingError"] = dtx.error
        self.assertEqual(session._map_exception(dtx).message.count("Request denied"), 1)

    def test_numeric_underlying_code_and_localized_errors(self):
        exc = dt_error("unspecified")
        exc.error.user_info["NSUnderlyingError"].code = 0xE8008021 - (1 << 32)
        mapped = session._map_exception(exc)
        self.assertIn("0xe8008021", mapped.message)
        self.assertIn("名额", mapped.hint or "")
        self.assertIn("开发者", session._map_exception(dt_error("未受信任的开发者")).hint or "")
        self.assertIn("解锁", session._map_exception(dt_error("设备已锁定")).hint or "")


class DeviceStatus(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lc = SimpleNamespace(
            udid="abcd-1234", product_version="26.0.1", all_values={}, close=AsyncMock(),
            get_developer_mode_status=AsyncMock(return_value=True),
        )
        self.enterContext(patch.object(session, "open_lockdown", AsyncMock(return_value=self.lc)))
        self.apps = AsyncMock(return_value={FINAL: app()})
        self.install = AsyncMock()
        self.profiles = AsyncMock(return_value=[SimpleNamespace(plist=profile())])
        self.tunnel = MagicMock()
        self.tunnel.__aenter__.return_value = SimpleNamespace(service=SimpleNamespace(address="loopback"))
        self.enterContext(patch.dict(sys.modules, {
            "pymobiledevice3.services.installation_proxy": SimpleNamespace(
                InstallationProxyService=self._service(get_apps=self.apps, install_from_local=self.install)),
            "pymobiledevice3.services.misagent": SimpleNamespace(
                MisagentService=self._service(copy_all=self.profiles)),
            "pymobiledevice3.remote.rsd_tunnel": SimpleNamespace(PreferredRsdTunnel=lambda **kwargs: self.tunnel),
        }))

    @staticmethod
    def _service(**methods):
        factory = MagicMock()
        factory.return_value.__aenter__.return_value = SimpleNamespace(**methods)
        return factory

    async def test_default_is_exact_and_status_does_not_expose_profile_secrets(self):
        self.assertFalse((await session.app_debug_status(BUNDLE))["installed"])
        self.profiles.assert_not_awaited()
        status = await session.app_debug_status(BUNDLE, allow_suffix=True, executable="Example", build="201")
        self.assertTrue(status["installed"])
        self.assertEqual(status["bundle_id"], FINAL)
        self.assertEqual(status["path"], "/app/Example.app")
        self.assertTrue(status["get_task_allow"])
        self.assertIs(status["profile_validated"], False)
        self.assertEqual(status["profile"], {
            "expiration_date": "2099-01-02T00:00:00+00:00",
            "expired": False, "target_udid_matched": True, "get_task_allow": True,
        })
        self.assertNotIn("PRIVATE-DEVICE", json.dumps(status))
        self.assertNotIn("ABCD1234", json.dumps(status))
        self.assertEqual((await session.app_debug_status(FINAL))["bundle_id"], FINAL)

    async def test_mismatch_and_ambiguity_are_rejected(self):
        for exe, build in (("Other", None), (None, "00201")):
            with self.assertRaises(XCrossDeviceError):
                await session.app_debug_status(FINAL, executable=exe, build=build)
        self.apps.return_value[BUNDLE] = app(BUNDLE)
        with self.assertRaises(XCrossDeviceError):
            await session.app_debug_status(BUNDLE, allow_suffix=True)
        self.apps.return_value = {FINAL: app("org.other.app")}
        with self.assertRaises(XCrossDeviceError):
            await session.app_debug_status(FINAL)
        self.apps.return_value = {BUNDLE + ".beta": app(), BUNDLE + ".1234567890": app(), "prefix." + BUNDLE: app()}
        self.assertFalse((await session.app_debug_status(BUNDLE, allow_suffix=True))["installed"])

    async def test_placeholder_is_not_installed(self):
        self.apps.return_value = {FINAL: {"IsPlaceholder": True, "CFBundleVersion": "201"}}
        status = await session.app_debug_status(BUNDLE, allow_suffix=True, executable="Example")
        self.apps.assert_awaited_with(application_type="User", show_placeholders=True)
        self.assertFalse(status["installed"])
        self.assertTrue(status["is_placeholder"])
        self.assertIsNone(status["get_task_allow"])
        self.assertTrue(status["profile"]["get_task_allow"])

    async def test_missing_and_denied_permissions_are_distinct(self):
        self.apps.return_value = {FINAL: app(Entitlements={"get-task-allow": False})}
        entry, = await session.list_apps()
        self.assertEqual(entry["executable"], "Example")
        self.assertIs(entry["get_task_allow"], False)
        self.assertIs(entry["profile_validated"], False)
        self.apps.return_value = {FINAL: app(Entitlements=None, ProfileValidated=None)}
        self.profiles.side_effect = PermissionError("PRIVATE-DEVICE")
        status = await session.app_debug_status(FINAL)
        self.assertTrue(status["installed"])
        self.assertIsNone(status["get_task_allow"])
        self.assertIsNone(status["profile_validated"])
        self.assertIsNone(status["profile"])
        self.assertNotIn("PRIVATE-DEVICE", json.dumps(status))

    async def test_profiles_match_device_team_and_expiry(self):
        past = profile(ExpirationDate=datetime.datetime(2001, 1, 2))
        self.profiles.return_value = [
            profile(TeamIdentifier=["OTHER12345"]), profile(ProvisionedDevices=["wrong"]), plistlib.dumps(past),
        ]
        report = (await session.app_debug_status(FINAL))["profile"]
        self.assertTrue(report["expired"])
        self.assertTrue(report["target_udid_matched"])
        self.profiles.return_value = [profile(ProvisionedDevices=["wrong"])]
        self.assertFalse((await session.app_debug_status(FINAL))["profile"]["target_udid_matched"])
        self.profiles.return_value = [past, profile("org.example.*", ProvisionsAllDevices=True)]
        current = (await session.app_debug_status(FINAL))["profile"]
        self.assertTrue(current["target_udid_matched"])
        self.assertFalse(current["expired"])
        self.profiles.return_value = [profile("org.unrelated.*")]
        self.assertIsNone((await session.app_debug_status(FINAL))["profile"])

    async def test_tunnel_failure_is_distinct_from_caller_failure(self):
        for exc in [RuntimeError("LLDB trust check timed out"), XCrossDeviceError("custom")]:
            with self.assertRaises(type(exc)) as caught:
                async with session.developer_provider_context():
                    raise exc
            self.assertIs(caught.exception, exc)
        with self.assertRaises(XCrossDeviceError) as launch:
            async with session.developer_provider_context():
                raise dt_error("0xe8008026")
        self.assertEqual(launch.exception.code, ExitCode.SIGNING_ERROR)
        self.tunnel.__aenter__.side_effect = RuntimeError("tunnel creation failed")
        with self.assertRaises(XCrossDeviceError) as creation:
            async with session.developer_provider_context():
                self.fail("must not be entered")
        self.assertEqual(creation.exception.code, ExitCode.DDI_OR_TUNNEL_ERROR)

    async def test_legacy_provider_remains_usable(self):
        self.lc.product_version = "16.6"
        async with session.developer_provider_context() as (provider, meta):
            self.assertIs(provider, self.lc)
            self.assertEqual(meta["transport"], "lockdown")
        self.tunnel.__aenter__.assert_not_awaited()
        self.lc.close.assert_awaited_once()

    async def test_prepare_never_reboots_a_device(self):
        amfi = SimpleNamespace(reveal_developer_mode_option_in_ui=AsyncMock(), enable_developer_mode=AsyncMock())
        mod = SimpleNamespace(AmfiService=lambda lc: amfi)
        self.lc.get_developer_mode_status.return_value = False
        with patch.dict(sys.modules, {"pymobiledevice3.services.amfi": mod}), patch.object(session, "mount_ddi") as mount:
            result = await session.prepare_device()
            self.assertFalse(result["ready"])
            self.assertIn("开发者模式", result["hint"])
            await session.prepare_device(enable_dev_mode=False)
            amfi.reveal_developer_mode_option_in_ui.assert_awaited_once()
            amfi.enable_developer_mode.assert_not_awaited()
            mount.assert_not_awaited()
            self.lc.get_developer_mode_status.return_value = True
            mount.return_value = {"status": "already_mounted"}
            self.assertTrue((await session.prepare_device())["ready"])

    async def test_install_uses_path_and_classifies_failure(self):
        self.install.side_effect = ValueError("0xe8008021")
        local = Path(__file__)
        with self.assertRaises(XCrossDeviceError) as failure:
            await session.install_app(local, verify=False)
        self.install.assert_awaited_once_with(local, handler=ANY)
        self.assertIn("名额", failure.exception.hint or "")
