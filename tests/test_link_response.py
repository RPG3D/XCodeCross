"""Windows command-line limits in the native linker and static archiver."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/xcross-proj"))
import build_executor as executor  # noqa: E402


class LinkResponseTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.build = Path(temp.name) / "build 目录"
        self.obj = self.build / "objects" / "arm64"
        self.output = self.build / "products" / "Game"
        self.objects: list[Path] = [self.obj / f"{i:03d}_a long object's name.o" for i in range(600)]

    def command(self, kind: str, objects: list[Path]) -> list[str]:
        target = {
            "kind": kind, "min_os": "15.0", "local_libs": ["local archive.a"],
            "system_frameworks": ["Foundation"], "other_ldflags": ["-Wl,-dead_strip"],
        }
        return executor._build_link_cmd(ROOT / "bin", "sdk", "iphoneos", target, "arm64", objects, self.output)

    def test_short_commands_are_unchanged(self):
        objects = self.objects[:2]
        paths = [str(obj) for obj in objects]
        self.assertEqual(self.command("static_library", objects), [
            str(ROOT / "bin/xcross-libtool.exe"), "-static", "-o", str(self.output), *paths,
        ])
        self.assertEqual(self.command("application", objects), [
            str(ROOT / "bin/xcross-ld.exe"), "--xcross-profile=sdk", "-arch", "arm64",
            "-miphoneos-version-min=15.0", "-Wl,-rpath,@executable_path/Frameworks", *paths,
            "local archive.a", "-framework", "Foundation", "-Wl,-dead_strip", "-o", str(self.output),
        ])
        self.assertFalse(self.obj.exists())

    def test_long_commands_keep_object_order_and_utf8_paths(self):
        self.assertGreater(len(subprocess.list2cmdline([str(p) for p in self.objects])), 32767)
        for kind in ("application", "static_library"):
            with self.subTest(kind=kind):
                cmd = self.command(kind, self.objects)
                self.assertLess(len(subprocess.list2cmdline(cmd)), 32767)
                rsp_arg, = [s for s in cmd if s.startswith("@")]
                rsp = Path(rsp_arg[1:])
                self.assertTrue(rsp.is_relative_to(self.build))
                self.assertEqual(rsp.read_text(encoding="utf-8").splitlines(),
                                 [f'"{obj.as_posix()}"' for obj in self.objects])
                long_as_short = [str(self.objects[0]) if arg == rsp_arg else arg for arg in cmd]
                self.assertEqual(long_as_short, self.command(kind, self.objects[:1]))

    def test_command_stamp_changes_only_when_inputs_change(self):
        cmd = self.command("application", self.objects)
        self.output.parent.mkdir(parents=True)
        self.output.touch()
        executor._record_stamp(self.output, cmd)
        self.assertFalse(executor._needs_rebuild(self.output, [], self.command("application", self.objects)))
        for changed in (self.objects[:-1], self.objects[::-1]):
            self.assertTrue(executor._needs_rebuild(self.output, [], self.command("application", changed)))

    def test_ninja_references_same_response_file_and_tracks_objects(self):
        units = [{"file": str(self.build / str(i) / "a long object's name.c")} for i in range(len(self.objects))]
        target = {
            "kind": "static_library", "min_os": "15.0", "name": "Game", "archs": ["arm64"],
            "obj_dir": str(self.obj.parent), "output_path": str(self.output), "compile_units": units,
        }
        plan = {
            "project": "Example.xcodeproj", "profile": {"name": "sdk"}, "configuration": "Debug",
            "platform": "iphoneos", "build_dir": str(self.build), "targets": [target],
        }
        ninja = executor.emit_build_ninja(plan, ROOT).read_text(encoding="utf-8")
        cmd = self.command("static_library", self.objects)
        self.assertIn(f"  cmd = {subprocess.list2cmdline(cmd)}\n", ninja)
        self.assertIn("@" + str(next(self.build.rglob("*.rsp"))), ninja)
        edge = next(line for line in ninja.splitlines() if ": run_cmd " in line)
        self.assertIn(executor._ninja_esc(str(self.objects[-1])), edge)


if __name__ == "__main__":
    unittest.main()
