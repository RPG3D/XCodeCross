"""Offline checks: no UE install, Apple SDK or game assets are needed."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from common import ROOT, verify_image
from ue59_patch import adapt_toolchain, replace_once
from verify_ue import verify_game


class AdapterTests(unittest.TestCase):
    def test_ue59_uses_current_upstream_template(self):
        original = ROOT / "ue5-patch/UBT/WindowsCrossIOSToolChain.cs"
        built = adapt_toolchain(original.read_text(encoding="utf-8-sig"))
        for marker in ("LinkAction.RootPaths = LinkEnvironment.RootPaths;",
                       "partial class WindowsCrossIOSToolChain",
                       "LocalFrameworkDirectory(Framework, CompileEnvironment.Platform",
                       "LocalFrameworkDirectory(Framework, LinkEnvironment.Platform",
                       "LinkAction.PrerequisiteItems.UnionWith(FrameworkPrerequisites(",
                       "XCROSS_LD64", "-fclang-abi-compat=4"):
            self.assertEqual(built.count(marker), 1, marker)
        inputs = built.index("foreach (FileItem InputFile", built.index('LinkArgs.Add("-ObjC")'))
        self.assertLess(inputs, built.index("foreach (FileReference Library in LinkEnvironment.Libraries)"))
        self.assertNotIn("GetEnvironmentBasePaths(LinkEnvironment)", built)

    def test_framework_dependencies_precede_strong_and_weak_link_selection(self):
        template = ROOT / "ue5-patch/UBT/WindowsCrossIOSToolChain.cs"
        built = adapt_toolchain(template.read_text(encoding="utf-8-sig"))
        link = built[built.index("public override FileItem LinkFiles"):]
        self.assertNotIn("XCROSS_MARKETPLACE_DIR", built)
        self.assertNotIn("Framework.GetFrameworkDirectory(", built)
        self.assertLess(link.index("FrameworkPrerequisites("), link.index("LinkEnvironment.WeakFrameworks.Contains"))
        self.assertLess(link.index("LocalFrameworkDirectory("), link.index("if (Framework.bLinkFramework)"))
        self.assertLess(link.index("if (Framework.bLinkFramework)"), link.index("LinkArgs.Add(Framework.Name)"))
        self.assertIn('LinkArgs.Add("-weak_framework")', link)

    def test_ambiguous_or_missing_marker_fails_closed(self):
        for source in ("none", "x x"):
            with self.assertRaises(ValueError):
                replace_once(source, "x", "override")

    @patch("builtins.print")
    def test_device_headers(self, _print):
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "Game"
            image.touch()
            env = {"XCROSS_LLVM_BIN": tmp}
            with patch("common.subprocess.check_output") as read:
                read.return_value = "MH_MAGIC_64 ARM64 ALL 0 EXECUTE\nplatform ios\ncmd LC_MAIN\n"
                verify_image(env, image, "EXECUTE")
                for bad in ("platform iossimulator\ncmd LC_MAIN", "platform ios", "platform macos\ncmd LC_MAIN"):
                    read.return_value = "MH_MAGIC_64 ARM64 ALL 0 EXECUTE\n" + bad
                    with self.assertRaises(ValueError):
                        verify_image(env, image, "EXECUTE")

    def test_reject_wrong_ue_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "Game"
            image.with_suffix(".target").write_text(json.dumps({"TargetName":"DifferentGame"}))
            with self.assertRaisesRegex(ValueError, "TargetName"):
                verify_game({}, image)


if __name__ == "__main__":
    unittest.main()
