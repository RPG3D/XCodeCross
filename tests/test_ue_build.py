"""Exercise UBT discovery and command composition without an engine or Apple SDK."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapters/ue5"))

import ue5_adapter
from ue_build import build_argv, build_env, ubt_command


class UeBuildTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="cross build ")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.engine = self.base / "Engine checkout"
        self.binaries = self.engine / "Engine/Binaries"
        self.binaries.mkdir(parents=True)
        self.project = self.file("Game workspace/Game Files/Project.uproject")
        self.root = self.base / "Tool chain"
        self.root.mkdir()
        clean = patch.dict(os.environ, {}, clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def file(self, name, content=""):
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def argv(self, **kwargs):
        return build_argv(engine_root=self.engine, project=self.project, target="GameTarget", **kwargs)

    def test_exe_and_independent_paths(self):
        exe = self.file(self.binaries / "DotNET/UnrealBuildTool.exe")
        extra = ["-NoUnity", "-CustomFlag=content with a space"]
        self.assertEqual(
            self.argv(extra_args=extra),
            [
                str(exe),
                "GameTarget",
                "IOS",
                "Development",
                "-architecture=arm64",
                f"-project={self.project}",
                "-ForceDebugInfo",
                *extra,
            ],
        )
        self.assertEqual(ubt_command(self.engine / "Engine"), [str(exe)])

    def test_dll_and_matching_bundled_runtime(self):
        dll = self.file(self.binaries / "DotNET/UnrealBuildTool/UnrealBuildTool.dll")
        root = self.binaries / "ThirdParty/DotNet"
        self.file(root / "8.0.9/win-x64/dotnet.exe")
        v8 = self.file(root / "8.0.12/win-x64/dotnet.exe")
        v10 = self.file(root / "10.1.0/win-x64/dotnet.exe")
        self.assertEqual(self.argv()[:2], [str(v10), str(dll)])
        self.file(dll.with_suffix(".runtimeconfig.json"), json.dumps({"runtimeOptions": {"tfm": "net8.0"}}))
        self.assertEqual(self.argv()[:2], [str(v8), str(dll)])

    def test_null_framework_uses_target_framework_moniker(self):
        dll = self.file(self.binaries / "DotNET/UnrealBuildTool/UnrealBuildTool.dll")
        root = self.binaries / "ThirdParty/DotNet"
        v8 = self.file(root / "8.0.12/win-x64/dotnet.exe")
        self.file(root / "10.0.1/win-x64/dotnet.exe")
        config = {"runtimeOptions": {"framework": None, "tfm": "net8.0"}}
        self.file(dll.with_suffix(".runtimeconfig.json"), json.dumps(config))
        self.assertEqual(self.argv()[:2], [str(v8), str(dll)])

    def test_explicit_ubt_host_configuration_and_arguments(self):
        self.file(self.binaries / "DotNET/UnrealBuildTool.exe")
        dll = self.file("Custom Tool Build/Custom.dll")
        host = self.file("Custom Host/dotnet.exe")
        args = self.argv(ubt=dll, dotnet=host, configuration="DebugGame", extra_args=["-ForceDebugInfo"])
        self.assertEqual(args[:5], [str(host), str(dll), "GameTarget", "IOS", "DebugGame"])
        self.assertEqual(args.count("-ForceDebugInfo"), 1)
        with self.assertRaises(FileNotFoundError):
            self.argv(ubt=dll, dotnet=self.base / "missing")
        with self.assertRaises(FileNotFoundError):
            self.argv(ubt=self.base / "missing.dll")

    def test_path_host_and_missing_tools(self):
        with self.assertRaisesRegex(FileNotFoundError, "UnrealBuildTool"):
            self.argv()
        dll = self.file(self.binaries / "DotNET/UnrealBuildTool.dll")
        host = self.file("on path/dotnet.exe")
        with patch("ue_build.shutil.which", return_value=str(host)):
            self.assertEqual(self.argv()[:2], [str(host), str(dll)])
        with (
            patch("ue_build.shutil.which", return_value=None),
            self.assertRaisesRegex(FileNotFoundError, "dotnet"),
        ):
            self.argv()
        os.environ["DOTNET_ROOT"] = str(host.parent)
        self.assertEqual(self.argv()[:2], [str(host), str(dll)])

    def test_win64_and_unversioned_bundled_runtime(self):
        exe = self.file(self.binaries / "Win64/UnrealBuildTool.exe")
        self.assertEqual(self.argv()[0], str(exe))
        dll = self.file(self.binaries / "DotNET/UnrealBuildTool/UnrealBuildTool.dll")
        host = self.file(self.binaries / "ThirdParty/DotNet/Windows/dotnet.exe")
        self.assertEqual(self.argv()[:2], [str(host), str(dll)])

    def test_bad_project_and_conflicting_flags(self):
        self.file(self.binaries / "DotNET/UnrealBuildTool.exe")
        for arg in ["-NoDebugInfo", "-StripSymbols", "-DebugInfo=None", "-ForceDebugInfo=false"]:
            with self.subTest(arg=arg), self.assertRaises(ValueError):
                self.argv(extra_args=[arg])
        with self.assertRaises(ValueError):
            build_argv(engine_root=self.engine, project=self.project.parent, target="Game")
        with self.assertRaises(FileNotFoundError):
            build_argv(engine_root=self.engine, project=self.base / "missing.uproject", target="Game")

    def test_named_sdk_and_child_only_environment(self):
        pdir = self.root / "profiles/custom"
        sdk = pdir / "Device SDK"
        sdk.mkdir(parents=True)
        (pdir / "darwin-rt").mkdir()
        self.file(pdir / "profile.json", json.dumps({"sdks": {"iphoneos": {"path": "Device SDK"}}}))
        os.environ.update(
            {"XCROSS_ROOT": "another toolchain", "XCROSS_PROFILE": "unrelated", "OTHER": "ignore"}
        )
        before = os.environ.copy()
        env = build_env(self.root, "custom")
        self.assertEqual(
            env,
            {
                "XCROSS_ROOT": str(self.root),
                "XCROSS_LOCAL_IOS": "1",
                "XCROSS_PROFILE": "custom",
                "XCROSS_IOS_SDK": str(sdk),
                "XCROSS_DARWIN_RT": str(pdir / "darwin-rt"),
            },
        )
        self.assertEqual(before, os.environ.copy())
        os.environ["XCROSS_PROFILE"] = "custom"
        os.environ["XCROSS_SDK"] = str(self.base / "generic SDK")
        self.assertEqual(build_env(self.root)["XCROSS_IOS_SDK"], os.environ["XCROSS_SDK"])
        os.environ["XCROSS_IOS_SDK"] = str(self.base / "device override")
        self.assertEqual(build_env(self.root)["XCROSS_IOS_SDK"], os.environ["XCROSS_IOS_SDK"])

    def test_external_profile_file_and_simulator_sdk(self):
        profile = self.file(
            "Standalone SDK/custom.json", json.dumps({"sdks": {"iphonesimulator": {"path": "sim"}}})
        )
        (profile.parent / "sim").mkdir()
        env = build_env(self.root, str(profile))
        self.assertEqual(env["XCROSS_PROFILE"], str(profile))
        self.assertEqual(env["XCROSS_IOSSIM_SDK"], str(profile.parent / "sim"))

    def test_legacy_profile_and_engine_selection(self):
        sdk = self.root / "sdks/iPhoneOS.sdk"
        sdk.mkdir(parents=True)
        self.assertNotIn("XCROSS_PROFILE", build_env(self.root))
        self.assertEqual(build_env(self.root)["XCROSS_IOS_SDK"], str(sdk))
        with self.assertRaises(FileNotFoundError):
            ue5_adapter.find_ue_root(None)
        os.environ["XCROSS_UE_ROOT"] = str(self.engine)
        self.assertEqual(ue5_adapter.find_ue_root(None), self.engine)
        with self.assertRaises(FileNotFoundError):
            ue5_adapter.find_ue_root(self.base / "missing")

    def legacy(self, **opts):
        return ue5_adapter.build_and_pack_ue5_legacy_target(
            pbxproj=self.base / "Generated.xcodeproj/project.pbxproj",
            legacy_target={"name": "GameTarget"},
            uproject=self.project,
            configuration=opts.pop("configuration", "Development"),
            sdk="iphoneos",
            xcross_root=self.root,
            profile_name=None,
            **opts,
        )

    def test_legacy_skip_compile_and_no_sign(self):
        binary = self.file(self.project.parent / "Binaries/IOS/GameTarget")
        with patch("ue5_adapter.subprocess.run") as run, redirect_stdout(io.StringIO()):
            self.assertEqual(self.legacy(skip_compile=True, no_sign=True, p12_file=self.base / "unused.p12"), 0)
        run.assert_called_once()
        args = run.call_args.args[0]
        self.assertIn(str(binary), args)
        self.assertIn("--no-sign", args)
        self.assertTrue({"--adhoc", "--p12-file", "--profile"}.isdisjoint(args))

    def test_legacy_compile_only(self):
        exe = self.file(self.binaries / "DotNET/UnrealBuildTool.exe")
        legacy = {"build_arguments_string": f'/other/path/Build.sh -Project="{self.project.as_posix()}"'}
        self.assertEqual(ue5_adapter.detect_ue5_uproject(self.base / "unused", legacy), self.project)
        with patch("ue5_adapter.subprocess.run") as run, redirect_stdout(io.StringIO()):
            self.assertEqual(self.legacy(ue_root_opt=self.engine, no_pack=True, force_debug_info=True), 0)
        run.assert_called_once()
        self.assertIn("-ForceDebugInfo", run.call_args.args[0])
        self.assertEqual(run.call_args.args[0][0], str(exe))
        self.assertIn(f"-project={self.project}", run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs["env"]["XCROSS_LOCAL_IOS"], "1")

    def test_shipping_does_not_pick_development_binary(self):
        self.file(self.project.parent / "Binaries/IOS/GameTarget")
        with self.assertRaises(FileNotFoundError):
            self.legacy(configuration="Shipping", skip_compile=True, no_sign=True)
