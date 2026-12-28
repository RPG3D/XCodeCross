"""Synthetic iPhoneOS images only. No signing identity, SDK or phone required."""

import datetime
import io
import json
import os
import plistlib
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/xcross-deploy"))

from xcross_device.debug_package import extract_debug_files, stage_ipa, validate_symbols
from xcross_device.ipa_inspect import _entitlements_flag, inspect_ipa_or_app, inspect_macho_bytes, inspect_macho_stream

APP = "Payload/Sample.app/"
FW = APP + "Frameworks/Helper.framework/"
IDENT = "org.example.sample"
OLD = uuid.UUID("01234567-89AB-CDEF-0123-456789ABCDEF")
NEW = uuid.UUID("ABBACAFE-0000-4000-8888-0123456789AB")


def entitlement_blob(xml):
    blob = struct.pack(">II", 0xFADE7171, 8 + len(xml)) + xml
    return struct.pack(">IIIII", 0xFADE0CC0, 20 + len(blob), 1, 5, 20) + blob


def image(uid=OLD, kind=2, platform=2, cpu=0x100000C, deps=(), debug=None, dwarf=None, rpaths=(), sig=b""):
    commands = [struct.pack("<II16s", 0x1B, 24, uid.bytes)]
    commands += [struct.pack("<II16sQ40x", 0x19, 72, b"__TEXT", 0x100000000)]
    if platform:
        commands += [struct.pack("<IIIIII", 0x32, 24, platform, 0, 0, 0)]
    for dep in deps:
        path = dep.encode() + b"\0"
        path += b"\0" * (-len(path) % 8)
        commands += [struct.pack("<IIIIII", 0xC, 24 + len(path), 24, 0, 0, 0) + path]
    for rpath in rpaths:
        path = rpath.encode() + b"\0"
        path += b"\0" * (-(12 + len(path)) % 8)
        commands += [struct.pack("<III", 0x8000001C, 12 + len(path), 12) + path]
    body = b""
    if kind == 10:
        if dwarf is None:
            dwarf = {b"__debug_info": b"debug info", b"__debug_line": b"debug line"}
        step = 72 + 80 * len(dwarf)
        start = 32 + sum(map(len, commands)) + step
        sections = b""
        for name, data in dwarf.items():
            sections += struct.pack("<16s16sQQI28x", name, b"__DWARF", len(body), len(data), start + len(body))
            body += data
        commands.append(
            struct.pack("<II16sQQQQiiII", 0x19, step, b"__DWARF", 0, len(body), start, len(body), 7, 3, len(dwarf), 0)
            + sections
        )
    if debug is not None:
        sig = entitlement_blob(plistlib.dumps({"get-task-allow": debug}))
    if sig:
        start = 32 + sum(map(len, commands)) + 16 + len(body)
        commands += [struct.pack("<IIII", 0x1D, 16, start, len(sig))]
    return (
        struct.pack("<8I", 0xFEEDFACF, cpu, 0, kind, len(commands), sum(map(len, commands)), 0, 0)
        + b"".join(commands)
        + body
        + sig
    )


def fat(data, wide=False):
    magic, fmt, nargs = (0xCAFEBABF, ">IIQQII", 6) if wide else (0xCAFEBABE, ">IIIII", 5)
    arch = struct.pack(fmt, *[0x100000C, 0, 4096, len(data), 12, 0][:nargs])
    return (struct.pack(">II", magic, 1) + arch).ljust(4096, b"\0") + data


def bundle(executable, bundle_id=IDENT):
    return plistlib.dumps(
        {"CFBundleIdentifier": bundle_id, "CFBundleExecutable": executable, "CFBundleVersion": "42"},
        fmt=plistlib.FMT_BINARY,
    )


def profile(allow):
    return (
        b"header"
        + plistlib.dumps(
            {
                "ExpirationDate": datetime.datetime(2099, 1, 1),
                "ProvisionedDevices": ["AA-BB"],
                "Entitlements": {"get-task-allow": allow, "application-identifier": "EXAMPLETEAM." + IDENT},
            }
        )
        + b"tail"
    )


def write_ipa(path, *, exe=None, allow=True, extra=None):
    files = {
        APP + "Info.plist": bundle("Sample"),
        APP + "Sample": image(debug=True) if exe is None else exe,
        APP + "_CodeSignature/CodeResources": b"original",
        APP + "embedded.mobileprovision": profile(allow),
        APP + "Assets.car": b"untouched",
        FW + "Info.plist": bundle("Helper", "org.example.helper"),
        FW + "Helper": fat(image(kind=6)),
        FW + "_CodeSignature/CodeResources": b"nested",
    }
    files.update(extra or {})
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)


class ImageTests(unittest.TestCase):
    def test_static_verify_always_checks_the_executable(self):
        cli = Path(__file__).resolve().parents[1] / "tools/xcross-cli/xcross.py"
        with tempfile.TemporaryDirectory() as tmp:
            ipa = Path(tmp) / "input.ipa"
            write_ipa(ipa, exe=image())
            result = subprocess.run(
                [sys.executable, str(cli), "sign", "verify", "--target", str(ipa), "--allow-adhoc", "--json"],
                capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"},
            )
            self.assertNotEqual(result.returncode, 0)
            report = json.loads(result.stdout)
            self.assertFalse(report["ok"])
            check = report["checks"]["static_verify_ipa"]
            self.assertFalse(check["data"]["macho"][0]["has_code_signature"])

    def test_existing_thin_and_universal_contract(self):
        for data in [image(), fat(image()), fat(image(), wide=True)]:
            with self.subTest(size=len(data)):
                (parsed,) = inspect_macho_bytes(data)
                self.assertEqual(parsed["uuid"], str(OLD).upper())
                self.assertEqual(parsed["arch"], "arm64")
                self.assertEqual(parsed["text_vmaddr"], 0x100000000)
                self.assertEqual(parsed["platform"], "iphoneos")
                self.assertEqual(parsed["filetype"], 2)
        self.assertEqual(inspect_macho_bytes(b"unrelated"), [])

    def test_profile_and_udid(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Result.ipa"
            write_ipa(path)
            data = inspect_ipa_or_app(path, "AA-BB")
            self.assertTrue(data["installable"])
            self.assertTrue(data["profile"]["get_task_allow"])
            self.assertFalse(inspect_ipa_or_app(path, "OTHER")["installable"])

    def test_reads_only_headers_of_large_dwarf(self):
        data = image(kind=10, platform=None)
        stream = io.BytesIO(data + b"x" * 8192)
        (parsed,) = inspect_macho_stream(stream, 6 * 1024**3)
        self.assertEqual(parsed["uuid"], str(OLD).upper())
        self.assertEqual(stream.tell(), 32 + struct.unpack_from("<I", data, 20)[0])

    def test_malformed_load_command_and_fat_offsets(self):
        bad_table = bytearray(image())
        struct.pack_into("<I", bad_table, 20, 0xFFFFFFFF)
        bad_size = bytearray(image())
        struct.pack_into("<I", bad_size, 36, 0x10000)
        bad_fat = bytearray(fat(image()))
        struct.pack_into(">I", bad_fat, 16, 0x80000000)
        for data in (bad_table, bad_size, bad_fat):
            with self.assertRaises(ValueError):
                inspect_macho_bytes(bytes(data))

    def test_malformed_entitlements_leave_permissions_unconfirmed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Sample.ipa"
            for xml in (
                b"not a plist", b"<plist><dict>", plistlib.dumps(["get-task-allow"]),
                b"<plist><date>invalid</date></plist>", b"<plist><key>unexpected</key></plist>",
            ):
                with self.subTest(xml=xml):
                    write_ipa(path, exe=image(sig=entitlement_blob(xml)))
                    result = inspect_ipa_or_app(path, "AA-BB")
                    self.assertTrue(result["profile"]["get_task_allow"])
                    self.assertIsNone(result["binary_get_task_allow"])
                    self.assertFalse(result["debuggable"])
                    self.assertTrue(any("get-task-allow" in warning for warning in result["warnings"]))

    def test_short_signature_reads_are_not_valid_claims(self):
        sig = entitlement_blob(plistlib.dumps({"get-task-allow": True}))
        for end in (10, 16, 25, len(sig) - 1):
            with self.subTest(end=end):
                self.assertIsNone(_entitlements_flag(io.BytesIO(sig[:end]), 0, len(sig)))
        with self.assertRaisesRegex(ValueError, "signature range"):
            truncated = image(sig=sig)[:-1]
            inspect_macho_stream(io.BytesIO(truncated), len(truncated), signatures=True)
        stream = io.BytesIO(sig)
        with patch.object(stream, "read", side_effect=OSError("disk failure")), self.assertRaisesRegex(OSError, "disk"):
            _entitlements_flag(stream, 0, len(sig))

    def test_ambiguous_or_oversized_slots_are_rejected_before_payload_read(self):
        claim = entitlement_blob(plistlib.dumps({"get-task-allow": True}))[20:]
        duplicate = struct.pack(">7I", 0xFADE0CC0, 28 + len(claim), 2, 5, 28, 5, 28) + claim
        self.assertIsNone(_entitlements_flag(io.BytesIO(duplicate), 0, len(duplicate)))
        size = 64 * 1024**2
        data = struct.pack(">7I", 0xFADE0CC0, 20 + size, 1, 5, 20, 0xFADE7171, size)
        stream = io.BytesIO(data)
        with patch.object(stream, "read", wraps=stream.read) as reads:
            self.assertIsNone(_entitlements_flag(stream, 0, 20 + size))
            self.assertLessEqual(sum(c.args[0] for c in reads.call_args_list), len(data))

    def test_deflated_universal_image_reads_slices_once_in_file_order(self):
        first, second = image(OLD, debug=True), image(NEW, cpu=7, debug=False)
        pos = 1024 * 1024
        # The architecture table need not follow the physical order of its slices.
        header = struct.pack(">II", 0xCAFEBABE, 2)
        header += struct.pack(">IIIII", 7, 0, 2 * pos, len(second), 12)
        header += struct.pack(">IIIII", 0x100000C, 0, pos, len(first), 12)
        raw = header.ljust(pos, b"\0") + first.ljust(pos, b"\0") + second
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("Sample", raw)
        with zipfile.ZipFile(archive) as z, z.open("Sample") as stream:
            with patch.object(archive, "read", wraps=archive.read) as reads:
                slices = inspect_macho_stream(stream, len(raw), signatures=True)
            self.assertEqual([s["uuid"] for s in slices], [str(NEW).upper(), str(OLD).upper()])
            self.assertEqual([s["get_task_allow"] for s in slices], [False, True])
            self.assertLessEqual(sum(c.args[0] for c in reads.call_args_list), z.getinfo("Sample").compress_size)

    def test_permissions_are_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Sample.ipa"
            for profile_flag, binary_flag, install, debug in (
                (True, True, True, True),
                (True, False, True, False),
                (False, True, False, False),
                (False, False, True, False),
                (True, None, False, False),
            ):
                with self.subTest(profile=profile_flag, binary=binary_flag):
                    write_ipa(path, exe=fat(image(debug=binary_flag), wide=True), allow=profile_flag)
                    with patch.object(zipfile.ZipFile, "read", side_effect=AssertionError("unbounded read")):
                        data = inspect_ipa_or_app(path, "aabb")
                    self.assertEqual(data["profile"]["get_task_allow"], profile_flag)
                    self.assertEqual(data["binary_get_task_allow"], binary_flag)
                    self.assertEqual(data["installable"], install)
                    self.assertEqual(data["debuggable"], debug)

    def test_unpacked_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Sample.ipa"
            write_ipa(path)
            with zipfile.ZipFile(path) as z:
                z.extractall(tmp)
            app = Path(tmp) / APP
            self.assertTrue(inspect_ipa_or_app(app)["debuggable"])
            (app / "Sample").unlink()
            self.assertFalse(inspect_ipa_or_app(app)["installable"])
            (app / "Info.plist").write_bytes(bundle("../escape"))
            with self.assertRaisesRegex(ValueError, "CFBundleExecutable"):
                inspect_ipa_or_app(app)


class PackageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / "Build Output"
        root.mkdir()
        self.src = root / "Base.ipa"
        self.output = root / "artifacts" / "Debug.ipa"
        self.bin = root / "RenamedBinary"
        self.dsym = root / "Renamed.dSYM"
        self.dwarf = self.dsym / "Contents/Resources/DWARF/UnrelatedFilename"
        self.dwarf.parent.mkdir(parents=True)
        self.bin.write_bytes(image(NEW, deps=["@rpath/Helper.framework/Helper"]))
        self.dwarf.write_bytes(fat(image(NEW, kind=10, platform=None), wide=True))
        write_ipa(self.src)

    def test_matching_symbols_by_uuid_not_basename(self):
        with patch.object(Path, "read_bytes", side_effect=AssertionError("unbounded read")):
            for target in (self.dsym, self.dwarf):
                self.assertEqual(
                    validate_symbols(self.bin, target),
                    {"uuid": str(NEW).upper(), "dwarf": str(self.dwarf.resolve())},
                )
            self.assertIsNone(validate_symbols(self.bin)["dwarf"])

    def test_invalid_symbols(self):
        for data in (image(kind=10), image(NEW), image(NEW, kind=10, cpu=7)):
            self.dwarf.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "MH_DSYM"):
                stage_ipa(self.src, self.output, binary=self.bin, dsym=self.dsym)
            self.assertFalse(self.output.exists())

    def test_matching_uuid_without_source_dwarf_is_not_debuggable(self):
        for sections in (
            {},
            {b"__debug_info": b"info"},
            {b"__debug_line": b"line"},
            {b"__debug_info": b"info", b"__debug_line": b""},
            {b"__debug_line": b"line", b"__debug_info": b""},
        ):
            with self.subTest(sections=sections):
                self.dwarf.write_bytes(image(NEW, kind=10, dwarf=sections))
                with self.assertRaisesRegex(ValueError, "__debug_info/__debug_line"):
                    validate_symbols(self.bin, self.dsym)
        self.dwarf.write_bytes(image(NEW, kind=10)[:-1])
        with self.assertRaisesRegex(ValueError, "__debug_info/__debug_line"):
            validate_symbols(self.bin, self.dwarf)

    def test_invalid_main(self):
        for data in (image(kind=6), image(platform=7), image(cpu=7), b"invalid"):
            self.bin.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "arm64 iPhoneOS executable"):
                validate_symbols(self.bin)
        write_ipa(self.src, exe=image(platform=7))
        with self.assertRaisesRegex(ValueError, "arm64 iPhoneOS"):
            stage_ipa(self.src, self.output, binary=self.bin)
        self.assertFalse(self.output.exists())

    def test_stage_with_replacement(self):
        original = self.src.read_bytes()
        with patch.object(zipfile.ZipFile, "read", side_effect=AssertionError("unbounded read")):
            staged = stage_ipa(self.src, self.output, binary=self.bin, dsym=self.dsym, bundle_id="org.example.debug")
        self.assertEqual(staged["uuid"], str(NEW).upper())
        self.assertEqual(staged["bundle_id"], "org.example.debug")
        self.assertEqual(staged["executable"], "Sample")
        self.assertEqual(staged["build"], "42")
        self.assertTrue(staged["requires_signing"])
        self.assertEqual(staged["framework_count"], 1)
        self.assertEqual(self.src.read_bytes(), original)
        self.assertFalse(inspect_ipa_or_app(self.output)["installable"])
        with zipfile.ZipFile(self.output) as z:
            self.assertIsNone(z.testzip())
            self.assertNotIn(APP + "embedded.mobileprovision", z.namelist())
            self.assertNotIn(APP + "_CodeSignature/CodeResources", z.namelist())
            self.assertEqual(z.read(FW + "_CodeSignature/CodeResources"), b"nested")
            self.assertEqual(z.read(APP + "Sample"), self.bin.read_bytes())
            self.assertEqual(z.read(APP + "Assets.car"), b"untouched")
            info = z.read(APP + "Info.plist")
            self.assertTrue(info.startswith(b"bplist"))
            self.assertEqual(plistlib.loads(info)["CFBundleIdentifier"], "org.example.debug")
            for path in (APP + "Sample", FW + "Helper"):
                member = z.getinfo(path)
                self.assertEqual(member.create_system, 3)
                self.assertEqual(member.external_attr >> 16 & 0o777, 0o755)

    def test_stage_original_binary_and_metadata(self):
        self.dwarf.write_bytes(image(kind=10))
        staged = stage_ipa(self.src, self.output, dsym=self.dwarf)
        self.assertEqual(staged["uuid"], str(OLD).upper())
        with zipfile.ZipFile(self.output) as z:
            self.assertEqual(z.read(APP + "Sample"), image(debug=True))
            self.assertEqual(z.read(APP + "Info.plist"), bundle("Sample"))

    def test_application_specific_runpath(self):
        lib = APP + "Runtime/Libraries/libTools.dylib"
        write_ipa(self.src, extra={lib: image(kind=6)})
        self.bin.write_bytes(image(NEW, deps=["@rpath/libTools.dylib"], rpaths=["@executable_path/Runtime/Libraries"]))
        stage_ipa(self.src, self.output, binary=self.bin)
        with zipfile.ZipFile(self.output) as z:
            self.assertEqual(z.getinfo(lib).external_attr >> 16 & 0o777, 0o755)

    def test_wrong_architecture_in_custom_library(self):
        lib = APP + "Runtime/libTools.dylib"
        write_ipa(self.src, extra={lib: image(kind=6, platform=7)})
        self.bin.write_bytes(image(NEW, deps=["@loader_path/Runtime/libTools.dylib"]))
        with self.assertRaisesRegex(ValueError, "iPhoneOS library"):
            stage_ipa(self.src, self.output, binary=self.bin)
        self.assertFalse(self.output.exists())

    def test_missing_dependency_or_mismatched_framework(self):
        self.bin.write_bytes(image(NEW, deps=["@rpath/Absent.framework/Absent"]))
        with self.assertRaisesRegex(ValueError, "Missing required embedded"):
            stage_ipa(self.src, self.output, binary=self.bin)
        write_ipa(self.src, extra={FW + "Helper": image(kind=6, platform=7)})
        with self.assertRaisesRegex(ValueError, "iPhoneOS library"):
            stage_ipa(self.src, self.output)
        self.assertFalse(self.output.exists())

    def test_rejects_unsafe_entries(self):
        link = zipfile.ZipInfo("Payload/symlink")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for bad in (
            "../outside",
            "C:/outside",
            "NUL.txt",
            "one?/asset",
            r"relative\path",
            "/outside",
            APP + "assets.car",
            APP + "file:stream",
            link,
        ):
            with self.subTest(path=bad):
                write_ipa(self.src, extra={bad: b"dummy"})
                if bad == r"relative\path":
                    # ZipInfo normalizes separators on Windows while writing.
                    self.src.write_bytes(self.src.read_bytes().replace(b"relative/path", rb"relative\path"))
                with self.assertRaises(ValueError):
                    stage_ipa(self.src, self.output)
                self.assertFalse(self.output.exists())

    def test_unsupported_metadata(self):
        for extra in (
            {"Payload/Second.app/Info.plist": bundle("Other")},
            {APP + "Info.plist": bundle("../escape")},
            {APP + "Info.plist": bundle("Missing")},
            {APP + "PlugIns/Other.appex/Info.plist": bundle("Other")},
        ):
            write_ipa(self.src, extra=extra)
            with self.assertRaises(ValueError):
                stage_ipa(self.src, self.output, bundle_id="org.example.debug")
            self.assertFalse(self.output.exists())

    def test_source_and_existing_output_preserved(self):
        self.output.parent.mkdir()
        self.output.write_bytes(b"existing artifact")
        for out in (self.src, self.output):
            original = out.read_bytes()
            with self.assertRaises(FileExistsError):
                stage_ipa(self.src, out)
            self.assertEqual(out.read_bytes(), original)

    def test_failed_write_never_publishes_partial_output(self):
        with patch("xcross_device.debug_package.shutil.copyfileobj", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                stage_ipa(self.src, self.output)
        self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_selective_debug_cache(self):
        lib = APP + "Frameworks/libExample.dylib"
        vendor = APP + "Frameworks/Vendor.framework/"
        extra = {
            lib: image(kind=6),
            vendor + "Info.plist": bundle("ActualName"),
            vendor + "ActualName": image(kind=6),
            vendor + "Resources/stuff": b"unused",
            APP + "PlugIns/Extension.appex/Frameworks/Vendor.framework/Info.plist": bundle("Unrelated"),
        }
        write_ipa(self.src, extra=extra)
        self.dwarf.write_bytes(image(kind=10))
        cache = self.output.parent
        binary, frameworks = cache / "Local Name", cache / "Frameworks"
        with patch.object(zipfile.ZipFile, "read", side_effect=AssertionError("unbounded read")):
            result = extract_debug_files(self.src, binary, frameworks, self.dsym)
        self.assertEqual(result["uuid"], str(OLD).upper())
        self.assertEqual(result["dwarf"], str(self.dwarf.resolve()))
        self.assertEqual(result["binary"], str(binary))
        self.assertEqual(result["frameworks"], str(frameworks))
        self.assertEqual(result["framework_count"], 2)
        self.assertEqual(result["dylib_count"], 1)
        self.assertEqual(result["bundle_id"], IDENT)
        self.assertEqual(result["build"], "42")
        self.assertEqual(result["executable"], "Sample")
        self.assertEqual(binary.read_bytes(), image(debug=True))
        self.assertEqual((frameworks / "Vendor.framework" / "ActualName").read_bytes(), extra[vendor + "ActualName"])
        self.assertEqual((frameworks / "libExample.dylib").read_bytes(), extra[lib])
        self.assertEqual(
            {p.relative_to(cache).as_posix() for p in cache.rglob("*") if p.is_file()},
            {
                "Local Name",
                "Frameworks/Helper.framework/Helper",
                "Frameworks/Helper.framework/Info.plist",
                "Frameworks/Vendor.framework/ActualName",
                "Frameworks/Vendor.framework/Info.plist",
                "Frameworks/libExample.dylib",
            },
        )

    def test_cache_frameworks_without_requiring_matching_main_dsym(self):
        libs = self.output.parent / "Libraries"
        result = extract_debug_files(self.src, frameworks=libs, dsym=self.dsym)
        self.assertIsNone(result["binary"])
        self.assertIsNone(result["dwarf"])
        self.assertEqual(result["framework_count"], 1)
        self.assertTrue((libs / "Helper.framework" / "Helper").is_file())

    def test_cache_main_only(self):
        with self.assertRaisesRegex(ValueError, "MH_DSYM"):
            extract_debug_files(self.src, binary=self.output, dsym=self.dsym)
        self.assertFalse(self.output.exists())
        result = extract_debug_files(self.src, binary=self.output)
        self.assertIsNone(result["frameworks"])
        self.assertEqual(result["framework_count"], 0)
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])

    def test_cache_rejects_unsafe_and_occupied_destinations(self):
        original = self.bin.read_bytes()
        with self.assertRaises(FileExistsError):
            extract_debug_files(self.src, self.bin, self.output)
        self.assertEqual(self.bin.read_bytes(), original)
        with self.assertRaises(FileExistsError):
            extract_debug_files(self.src, self.output, self.dsym)
        with self.assertRaisesRegex(ValueError, "overlap"):
            extract_debug_files(self.src, self.output, self.output.parent)
        with self.assertRaises(ValueError):
            extract_debug_files(self.src)
        write_ipa(self.src, extra={APP + "Frameworks/../escape.dylib": image(kind=6)})
        with self.assertRaises(ValueError):
            extract_debug_files(self.src, frameworks=self.output)
        self.assertFalse(self.output.exists())

    def test_cache_rolls_back_on_late_error(self):
        libs = self.output.parent / "Libraries"
        write_ipa(self.src, extra={APP + "Frameworks/libWrong.dylib": image(kind=6, platform=7)})
        with self.assertRaisesRegex(ValueError, "iPhoneOS library"):
            extract_debug_files(self.src, self.output, libs)
        self.assertFalse(self.output.exists())
        self.assertFalse(libs.exists())
