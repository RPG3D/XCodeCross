"""Exercise resource and IPA transfers without Apple services or device dependencies."""

import asyncio
import hashlib
import plistlib
import sys
import unittest
import zipfile
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/xcross-deploy"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/xcross-cli"))

import xcross
from xcross_device import bundle_runner
from xcross_device import resource_sync as sync  # noqa: E402
from xcross_device import session  # noqa: E402
from xcross_device.errors import XCrossDeviceError  # noqa: E402


class FakeAFC:
    """Small in-memory filesystem with the subset of AFC used by the uploader."""

    def __init__(self):
        self.dirs = {"", "Documents"}
        self.files = {}
        self.links = set()
        self.free = 500
        self.writes = []
        self.published = []
        self.removed = []
        self.opened = set()
        self.disconnect = False
        self.corrupt = False

    async def get_device_info(self):
        return {"FSFreeBytes": str(self.free)}

    async def listdir(self, name):
        parent = name.strip("/")
        assert parent in self.dirs
        return [
            f.rpartition("/")[2]
            for f in self.dirs | self.files.keys() | self.links
            if f and f.rpartition("/")[0] == parent
        ]

    async def stat(self, name):
        if name in self.links:
            return {"st_ifmt": "S_IFLNK", "LinkTarget": "unrelated"}
        if name in self.dirs:
            return {"st_ifmt": "S_IFDIR"}
        return {"st_ifmt": "S_IFREG", "st_size": len(self.files[name]), "st_nlink": 1}

    async def exists(self, name):
        return name in self.dirs or name in self.files or name in self.links

    async def makedirs(self, name):
        assert name.rpartition("/")[0] in self.dirs
        self.dirs.add(name)

    async def get_file_hash(self, name):
        return hashlib.sha1(self.files[name], usedforsecurity=False).digest()

    async def fopen(self, name, mode):
        assert mode == "a"
        self.opened.add(name)
        self.files.setdefault(name, b"")
        return name

    async def fwrite(self, handle, data):
        assert handle in self.opened and len(data) <= sync._CHUNK
        self.writes.append(len(data))
        self.files[handle] += data
        if self.disconnect:
            raise ConnectionError("interrupted")

    async def fclose(self, handle):
        self.opened.remove(handle)
        if self.corrupt:
            self.files[handle] = b"?" * len(self.files[handle])

    async def rename(self, source, dest):
        assert dest not in self.files and source not in self.opened
        self.published.append(dest)
        self.files[dest] = self.files.pop(source)

    async def rm_single(self, name, force=False):
        self.removed.append(name)
        return self.files.pop(name, None) is not None


class ContainerLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_exit_afc_context_before_lockdown_on_success_error_and_cancellation(self):
        for error in (None, ConnectionError, asyncio.CancelledError):
            with self.subTest(error=error):
                service = AsyncMock()
                service.__aenter__.return_value = service
                create = AsyncMock(return_value=service)
                module = SimpleNamespace(HouseArrestService=SimpleNamespace(create=create))
                device = SimpleNamespace(close=AsyncMock())

                async def exit_service(*args):
                    device.close.assert_not_awaited()

                service.__aexit__.side_effect = exit_service
                with (
                    patch.object(session, "open_lockdown", AsyncMock(return_value=device)),
                    patch.dict(sys.modules, {"pymobiledevice3.services.house_arrest": module}),
                    self.assertRaises(error) if error else nullcontext(),
                ):
                    async with sync._container("org.example.game", "device") as afc:
                        self.assertIs(afc, service)
                        if error:
                            raise error()
                create.assert_awaited_once_with(device, bundle_id="org.example.game", documents_only=False)
                service.__aexit__.assert_awaited_once_with(error, ANY, ANY)
                device.close.assert_awaited_once()


class ResourceSyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.data = self.root / "first file"
        self.data.write_bytes(b"12345678")
        self.command = self.root / "last"
        self.command.write_bytes(b"go")
        self.mappings = [(self.data, "Library/Caches/file"), (self.command, "Documents/last")]
        self.afc = FakeAFC()
        self.connections = []

        @asynccontextmanager
        async def container(bundle_id, udid):
            self.connections.append((bundle_id, udid))
            yield self.afc

        for mock in (patch.object(sync, "_container", container), patch.object(sync, "_CHUNK", 3)):
            mock.start()
            self.addCleanup(mock.stop)

    async def run_sync(self, mappings=None, dry_run=False):
        return await sync.sync_resources(
            "org.example.game",
            self.mappings if mappings is None else mappings,
            udid="" if dry_run else "test-phone",
            dry_run=dry_run,
        )

    async def test_offline_inventory_preserves_order(self):
        nested = self.root / "tree/subdir"
        nested.mkdir(parents=True)
        (nested / "map").write_bytes(b"xyz")
        for name in ("b.bin", "a.bin"):
            (self.root / name).write_bytes(b"x")
        result = await self.run_sync(
            [(self.root / "tree", "Library/Data/"), (self.root / "*.bin", "Library/Drops"), self.mappings[-1]],
            dry_run=True,
        )
        self.assertEqual(result["file_count"], 4)
        self.assertEqual(result["total_bytes"], 7)
        self.assertEqual(
            result["destinations"],
            ["Library/Data/subdir/map", "Library/Drops/a.bin", "Library/Drops/b.bin", "Documents/last"],
        )
        self.assertEqual(self.connections, [])

    async def test_preview_large_files_uses_only_metadata(self):
        size = 2**34 + 11
        original = sync._local_stat

        def virtual_stat(path):
            st = original(path)
            if path == self.data:
                return SimpleNamespace(st_mode=st.st_mode, st_size=size, st_mtime_ns=st.st_mtime_ns)
            return st

        with (
            patch.object(sync, "_local_stat", virtual_stat),
            patch.object(Path, "open", side_effect=AssertionError),
        ):
            report = await self.run_sync(dry_run=True)
        self.assertEqual(report["total_bytes"], size + 2)
        self.assertFalse(self.connections)

    async def test_explicit_device_required_for_live_write(self):
        for bundle, udid in [("", "phone"), ("org.example.game", "")]:
            with self.assertRaises(XCrossDeviceError):
                await sync.sync_resources(bundle, self.mappings, udid=udid)
        self.assertFalse(self.connections)

    async def test_reject_invalid_mappings_before_opening_container(self):
        for name in ("", ".", "..", "/absolute", "Documents//x", "a/../x", "a/./x", "a\\b", "C:/x", "Documents/"):
            with self.subTest(path=name), self.assertRaises(XCrossDeviceError):
                await self.run_sync([(self.data, name)])
        for a, b in [
            ("a", "A"),
            ("a", "a/b"),
            ("a/b", "a"),
            ("a/b", "A/c"),
            ("a", "a.xcross.part"),
            ("a", "a"),
            ("a/é", "a/e\u0301"),
        ]:
            with self.subTest(paths=(a, b)), self.assertRaises(XCrossDeviceError):
                await self.run_sync([(self.data, a), (self.command, b)])
        for src in ("*.absent", "*/file", "**.bin"):
            with self.subTest(src=src), self.assertRaises(XCrossDeviceError):
                await self.run_sync([(self.root / src, "Documents")])
        with self.assertRaises(XCrossDeviceError):
            await self.run_sync([])
        self.assertEqual(self.connections, [])

    async def test_local_symlink_rejected_even_inside_tree(self):
        folder = self.root / "dir"
        folder.mkdir()
        try:
            (folder / "link").symlink_to(self.data)
        except OSError as exc:
            self.skipTest(f"Host cannot create symlinks: {exc}")
        with self.assertRaises(XCrossDeviceError):
            await self.run_sync([(folder, "Documents/Folder")])
        self.assertFalse(self.connections)

    async def test_disconnect_resume_then_skip(self):
        self.afc.disconnect = True
        with self.assertRaises(ConnectionError):
            await self.run_sync()
        self.assertEqual(self.afc.files, {"Library/Caches/file.xcross.part": b"123"})
        self.assertFalse(self.afc.opened)
        self.afc.disconnect = False
        self.afc.free = 7  # Only the remaining five data bytes and the final marker.
        report = await self.run_sync()
        self.assertEqual(report["resumed_files"], 1)
        self.assertEqual(report["sent_bytes"], 7)
        self.assertEqual(self.afc.files, {"Library/Caches/file": b"12345678", "Documents/last": b"go"})
        self.assertEqual(self.afc.published, ["Library/Caches/file", "Documents/last"])
        self.assertEqual(self.afc.writes, [3, 3, 2, 2])
        self.afc.free = 0
        report = await self.run_sync()
        self.assertEqual(report["sent_bytes"], 0)
        self.assertEqual(report["skipped_files"], 2)
        self.assertEqual(len(self.afc.writes), 4)
        self.assertEqual(self.connections, [("org.example.game", "test-phone")] * 3)

    async def test_reject_conflicts_and_wrong_prefix(self):
        for name, payload in [
            ("last", b"xx"),
            ("last.xcross.part", b"x"),
            ("last.xcross.part", b"go!"),
            ("LAST", b"go"),
            ("last", b"g"),
        ]:
            self.afc.files = {"Documents/" + name: payload}
            with self.subTest(filename=name, data=payload), self.assertRaises(XCrossDeviceError):
                await self.run_sync([self.mappings[-1]])
            self.assertEqual(self.afc.files, {"Documents/" + name: payload})
        self.assertFalse(self.afc.writes)

    async def test_no_traversal_of_remote_links(self):
        for link in ("Library", "Documents/last", "Documents/last.xcross.part"):
            self.afc.links = {link}
            with self.subTest(link=link), self.assertRaises(XCrossDeviceError):
                await self.run_sync()
        self.assertFalse(self.afc.files)

    async def test_no_space_or_corruption_never_activates(self):
        self.afc.free = 9
        with self.assertRaises(XCrossDeviceError):
            await self.run_sync()
        self.assertEqual(self.afc.dirs, {"", "Documents"})
        self.afc.free = 10
        self.afc.corrupt = True
        with self.assertRaises(XCrossDeviceError):
            await self.run_sync()
        self.assertFalse(self.afc.published)
        self.assertFalse(self.afc.opened)
        self.assertNotIn("Documents/last", self.afc.files)

    async def test_empty_file_and_completed_partial(self):
        self.data.write_bytes(b"")
        self.afc.files["Documents/last.xcross.part"] = b"go"
        report = await self.run_sync()
        self.assertEqual(report["sent_bytes"], 0)
        self.assertEqual(self.afc.files, {"Library/Caches/file": b"", "Documents/last": b"go"})
        self.assertFalse(self.afc.writes)

    async def test_new_destination_appearing_during_upload_is_preserved(self):
        close = self.afc.fclose

        async def concurrent_write(handle):
            await close(handle)
            self.afc.files["Library/Caches/file"] = b"other data"

        with patch.object(self.afc, "fclose", concurrent_write), self.assertRaises(XCrossDeviceError):
            await self.run_sync()
        self.assertEqual(self.afc.files["Library/Caches/file"], b"other data")
        self.assertFalse(self.afc.published)


class InstallUploadTests(unittest.IsolatedAsyncioTestCase):
    staging = "/PublicStaging/pymobiledevice3"

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ipa = Path(temp.name) / "App to install.IPA"
        info = {"CFBundleIdentifier": "org.example.sample", "CFBundleExecutable": "Example"}
        with zipfile.ZipFile(self.ipa, "w") as archive:
            archive.writestr("Payload/Example.app/Info.plist", plistlib.dumps(info))
            archive.writestr("Payload/Example.app/Example", b"binary")
            archive.writestr("Payload/Example.app/embedded.mobileprovision", b"not a profile")
        self.data = self.ipa.read_bytes()
        self.afc = FakeAFC()
        self.afc.dirs.add("/PublicStaging")
        self.unrelated = self.staging + "/unrelated.ipa"
        self.afc.files[self.unrelated] = b"other"
        self.proxy = AsyncMock()
        self.proxy.get_apps.return_value = {"org.example.sample": {"CFBundleIdentifier": "org.example.sample"}}
        self.device = SimpleNamespace(udid="test-phone", close=AsyncMock())
        self.enterContext(patch.object(session, "open_lockdown", AsyncMock(return_value=self.device)))
        self.chunk = len(self.data) // 3 + 1
        self.enterContext(patch.object(sync, "_CHUNK", self.chunk))
        self.inspect = self.enterContext(patch.object(session, "inspect_ipa_or_app"))
        self.inspect.return_value = {"installable": True, "bundle_id": "org.example.sample"}
        self.afc_factory = MagicMock()
        self.afc_factory.return_value.__aenter__.return_value = self.afc
        proxy_factory = MagicMock()
        proxy_factory.return_value.__aenter__.return_value = self.proxy
        self.enterContext(
            patch.dict(
                sys.modules,
                {
                    "pymobiledevice3.services.afc": SimpleNamespace(AfcService=self.afc_factory),
                    "pymobiledevice3.services.installation_proxy": SimpleNamespace(
                        InstallationProxyService=proxy_factory, TEMP_REMOTE_BASEDIR=self.staging
                    ),
                },
            )
        )

    def assert_clean(self):
        self.assertEqual(self.afc.files, {self.unrelated: b"other"})
        self.assertFalse(self.afc.opened)
        self.assertEqual(len(self.afc.removed), 1)
        self.assertNotEqual(self.afc.removed[0], self.unrelated)
        self.assertTrue(self.afc.removed[0].startswith(self.staging + "/"))
        self.assertTrue(self.afc.removed[0].endswith(".ipa"))

    async def test_verified_stream_and_clean_install(self):
        async def install(command, options, handler, name):
            self.assertEqual((command, options), ("Install", {}))
            self.assertEqual(self.afc.files[name], self.data)
            self.assertFalse(self.afc.opened)
            self.proxy.uninstall.assert_awaited_once_with("org.example.sample")
            handler(100)

        self.proxy.send_package.side_effect = install
        with patch.object(Path, "read_bytes", side_effect=AssertionError("unexpected whole-file read")):
            result = await session.install_app(self.ipa, clean=True)
        self.assertTrue(result["installed"])
        self.assertTrue(result["clean_reinstall"])
        self.inspect.assert_called_once_with(self.ipa, target_udid=self.device.udid)
        self.assertEqual(self.afc.writes, [self.chunk, self.chunk, len(self.data) - 2 * self.chunk])
        self.proxy.install_from_local.assert_not_awaited()
        self.assert_clean()
        self.proxy.send_package.assert_awaited_once_with("Install", {}, ANY, self.afc.removed[0])

    async def test_clean_without_verifying_reads_only_the_target_identity(self):
        result = await session.install_app(self.ipa, verify=False, clean=True)
        self.inspect.assert_not_called()
        self.proxy.get_apps.assert_awaited_once_with(
            application_type="User", bundle_identifiers=["org.example.sample"],
        )
        self.proxy.uninstall.assert_awaited_once_with("org.example.sample")
        self.proxy.send_package.assert_awaited_once()
        self.assertEqual(result["bundle_id"], "org.example.sample")
        self.assertTrue(result["clean_reinstall"])
        self.assertIsNone(result["inspection"])
        self.assert_clean()

    async def test_clean_app_directory_without_existing_target_is_a_first_install(self):
        app = self.ipa.parent / "Example.app"
        app.mkdir()
        (app / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": "org.example.sample", "CFBundleExecutable": "Example",
        }))
        (app / "Example").write_bytes(b"binary")
        self.proxy.get_apps.return_value = {"org.example.another": {}}
        result = await session.install_app(app, verify=False, clean=True)
        self.assertEqual(result["bundle_id"], "org.example.sample")
        self.assertFalse(result["clean_reinstall"])
        self.proxy.uninstall.assert_not_awaited()
        self.proxy.install_from_local.assert_awaited_once_with(app, handler=ANY)

    async def test_clean_refuses_ambiguous_or_invalid_unverified_package(self):
        for names, identifier, executable in (
            (["One", "Two"], "org.example.sample", True),
            (["One"], "../bad", True),
            (["One"], "", True),
            (["One"], "org.example.sample", False),
        ):
            with self.subTest(names=names, identifier=identifier, executable=executable):
                with zipfile.ZipFile(self.ipa, "w") as archive:
                    for name in names:
                        archive.writestr(f"Payload/{name}.app/Info.plist", plistlib.dumps({
                            "CFBundleIdentifier": identifier, "CFBundleExecutable": name,
                        }))
                        if executable:
                            archive.writestr(f"Payload/{name}.app/{name}", b"binary")
                with self.assertRaises(XCrossDeviceError):
                    await session.install_app(self.ipa, verify=False, clean=True)
        self.proxy.uninstall.assert_not_awaited()
        self.proxy.send_package.assert_not_awaited()
        self.afc_factory.assert_not_called()

    async def test_redeploy_clean_conflict_stops_before_device_or_run_directory(self):
        out = self.ipa.parent / "run"
        with (
            patch.object(bundle_runner, "inspect_ipa_or_app", return_value={"bundle_id": "org.example.sample"}),
            patch.object(bundle_runner, "get_device_info", side_effect=AssertionError("unexpected device call")) as device,
            patch.object(bundle_runner, "kill_process") as kill,
        ):
            for verify in (True, False):
                with self.assertRaisesRegex(XCrossDeviceError, "Bundle ID"):
                    await bundle_runner.run_redeploy_bundle(
                        self.ipa, "org.example.other", clean=True, verify=verify, out_dir=out,
                    )
            device.assert_not_called()
            kill.assert_not_called()
            self.assertFalse(out.exists())

    async def test_redeploy_clean_rechecks_identity_if_package_changed(self):
        async def replace_ipa(*args, **kwargs):
            with zipfile.ZipFile(self.ipa, "w") as archive:
                archive.writestr("Payload/Example.app/Info.plist", plistlib.dumps({
                    "CFBundleIdentifier": "org.example.different", "CFBundleExecutable": "Example",
                }))
                archive.writestr("Payload/Example.app/Example", b"binary")

        with (
            patch.object(bundle_runner, "get_device_info", return_value={"udid": "device"}),
            patch.object(bundle_runner, "kill_process", side_effect=replace_ipa) as kill,
            patch.object(bundle_runner, "crash_list", side_effect=AssertionError("unexpected crash list")),
            patch.object(bundle_runner, "collect_syslog"),
            patch.object(bundle_runner, "launch_app", side_effect=AssertionError("unexpected launch")),
            self.assertRaisesRegex(XCrossDeviceError, "Bundle ID"),
        ):
            await bundle_runner.run_redeploy_bundle(
                self.ipa, None, clean=True, verify=False, out_dir=self.ipa.parent / "run",
            )
        kill.assert_awaited_once_with("org.example.sample", udid="device")
        self.proxy.uninstall.assert_not_awaited()
        self.proxy.send_package.assert_not_awaited()
        self.afc_factory.assert_not_called()

    async def test_install_frontend_respects_explicit_clean_target(self):
        opts = xcross.build_parser().parse_args([
            "install", "ios-device", "--action", "install", "--ipa", str(self.ipa),
            "--bundle-id", "org.example.other", "--clean", "--no-verify", "--json",
        ])
        with (
            patch.object(xcross, "_run_proc", side_effect=AssertionError("unexpected USB bridge")),
            patch.object(xcross, "_emit", return_value=1) as emit,
        ):
            self.assertNotEqual(xcross.cmd_install_ios_device(opts), 0)
            self.assertIn("Bundle ID", emit.call_args.args[0]["error"])

    async def test_clean_does_not_install_if_lookup_or_uninstall_fails(self):
        for method in ("get_apps", "uninstall"):
            with self.subTest(method=method):
                self.afc.removed.clear()
                with patch.object(self.proxy, method, AsyncMock(side_effect=OSError("transport disconnected"))):
                    with self.assertRaisesRegex(XCrossDeviceError, "transport disconnected"):
                        await session.install_app(self.ipa, clean=True)
                self.proxy.send_package.assert_not_awaited()
                self.assert_clean()

    async def test_clean_rejects_wrong_container_or_mismatched_identity_before_removal(self):
        parent = self.ipa.parent / "Payload"
        (parent / "Example.app").mkdir(parents=True)
        with self.assertRaises(XCrossDeviceError):
            await session.install_app(parent, clean=True)
        self.inspect.return_value["bundle_id"] = "org.example.different"
        with self.assertRaises(XCrossDeviceError):
            await session.install_app(self.ipa, clean=True)
        with zipfile.ZipFile(self.ipa, "a") as archive:
            archive.writestr("Payload/Other.bundle/Info.plist", b"carrier")
        with self.assertRaises(XCrossDeviceError):
            await session.install_app(self.ipa, verify=False, clean=True)
        self.proxy.uninstall.assert_not_awaited()
        self.proxy.get_apps.assert_not_awaited()
        self.afc_factory.assert_not_called()

    async def test_corrupted_or_interrupted_upload_keeps_previous_app(self):
        for failure in ("corrupt", "disconnect"):
            with self.subTest(failure=failure), patch.object(self.afc, failure, True):
                self.afc.removed.clear()
                with self.assertRaises(XCrossDeviceError):
                    await session.install_app(self.ipa, clean=True)
                self.proxy.uninstall.assert_not_awaited()
                self.proxy.send_package.assert_not_awaited()
                self.assert_clean()

    async def test_install_error_preserves_diagnostic_and_cleans_ipa(self):
        self.proxy.send_package.side_effect = ValueError("0xe8008021")
        with self.assertRaises(XCrossDeviceError) as error:
            await session.install_app(self.ipa)
        self.assertIn("名额", error.exception.hint or "")
        self.assert_clean()

    async def test_failed_precheck_and_staging_collision_never_delete(self):
        self.inspect.return_value = {"installable": False, "issues": ["missing signature"]}
        with self.assertRaisesRegex(XCrossDeviceError, "missing signature"):
            await session.install_app(self.ipa, clean=True)
        self.afc_factory.assert_not_called()
        with patch.object(sync.uuid, "uuid4", return_value="unrelated"), self.assertRaises(XCrossDeviceError):
            await session.install_app(self.ipa, verify=False)
        self.proxy.uninstall.assert_not_awaited()
        self.proxy.send_package.assert_not_awaited()
        self.assertFalse(self.afc.removed)
        self.assertFalse(self.afc.writes)
        self.assertEqual(self.afc.files[self.unrelated], b"other")

    async def test_directories_and_carrier_bundles_keep_native_handler(self):
        directory = self.ipa.parent / "Example.app"
        directory.mkdir()
        carrier = self.ipa.with_suffix(".ipcc")
        carrier.write_bytes(b"carrier")
        for path in [directory, carrier]:
            await session.install_app(path, verify=False)
            self.proxy.install_from_local.assert_awaited_with(path, handler=ANY)
        self.afc_factory.assert_not_called()
        self.inspect.assert_not_called()
