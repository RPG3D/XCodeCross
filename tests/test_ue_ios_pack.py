"""UE iOS startup regressions: Windows strip and the UIKit scene lifecycle."""
import plistlib
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/xcross-pack"))
from xcross_pack import generate_info_plist, ios_executable, uses_ue_scene_delegate


def game(offset=0, uid=1, scene=True):
    text = struct.pack("<II16sQQQQiiII", 25, 72, b"__TEXT", 0x100000000,
                       16384, offset, 16384, 5, 5, 0, 0)
    commands = text + struct.pack("<II16s", 27, 24, bytes([uid]) * 16)
    header = struct.pack("<8I", 0xfeedfacf, 0x100000c, 0, 2, 2, len(commands), 0, 0)
    names = b"\0IOSAppDelegate\0" + (b"IOSSceneDelegate\0" if scene else b"")
    return (header + commands + names).ljust(16384 + offset, b"\0")


class UnrealIOSPack(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.binary = Path(tmp.name) / "Game-IOS-Shipping"
        self.stripped = self.binary.with_suffix(".stripped")
        self.binary.write_bytes(game())

    def test_strip_fallback_requires_matching_build(self):
        self.stripped.write_bytes(game(16384))
        self.assertEqual(ios_executable(self.stripped), self.binary)
        self.binary.write_bytes(game(uid=2))
        with self.assertRaisesRegex(ValueError, "__TEXT"):
            ios_executable(self.stripped)
        self.binary.unlink()
        with self.assertRaisesRegex(ValueError, "__TEXT"):
            ios_executable(self.stripped)

    def test_valid_stripped_file_is_kept(self):
        self.stripped.write_bytes(game())
        self.assertEqual(ios_executable(self.stripped), self.stripped)

    def plist(self, base=None):
        template = self.binary.with_suffix(".plist")
        template.write_bytes(plistlib.dumps(base or {}))
        out = self.binary.with_suffix(".out")
        profile = Mock()
        profile.plist_dt_metadata.return_value = {}
        generate_info_plist(out, "Game", "Game", "org.example.Game", "1.0", "7", "17.0", profile,
                            base_plist=template, ue_scene_delegate=uses_ue_scene_delegate(self.binary))
        return plistlib.loads(out.read_bytes())

    def test_scene_startup_and_custom_plist(self):
        role = "UIWindowSceneSessionRoleApplication"
        scene = self.plist()["UIApplicationSceneManifest"]
        self.assertFalse(scene["UIApplicationSupportsMultipleScenes"])
        entry = scene["UISceneConfigurations"][role][0]
        self.assertEqual(entry["UISceneDelegateClassName"], "IOSSceneDelegate")
        entry["UISceneDelegateClassName"] = "CustomDelegate"
        self.assertEqual(self.plist({"UIApplicationSceneManifest": scene})["UIApplicationSceneManifest"], scene)

    def test_legacy_delegate_is_untouched(self):
        self.binary.write_bytes(game(scene=False))
        self.assertNotIn("UIApplicationSceneManifest", self.plist())
