#!/usr/bin/env python3
"""
Apply or revert XCodeCross Native Windows -> iOS ARM64 patches to a UE 5.5.x source tree.

Modified files (4 surgical UBT edits + 1 new file + 1 surgical UAT edit):
  1. Engine/Source/Programs/UnrealBuildTool/Platform/IOS/WindowsCrossIOSToolChain.cs (added)
  2. Engine/Source/Programs/UnrealBuildTool/ToolChain/RemoteMac.cs
  3. Engine/Source/Programs/UnrealBuildTool/Platform/Mac/ApplePlatformSDK.cs
  4. Engine/Source/Programs/UnrealBuildTool/Platform/IOS/UEBuildIOS.cs
  5. Engine/Source/Programs/AutomationTool/IOS/IOSPlatform.Automation.cs
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

MARKER_BEGIN = "// [XCodeCross BEGIN]"
MARKER_END = "// [XCodeCross END]"


def inject_once(file_path: Path, anchor: str, snippet: str, after: bool = True, unique_tag: str | None = None) -> bool:
    text = file_path.read_text(encoding="utf-8")
    check_key = unique_tag or MARKER_BEGIN
    if check_key in text:
        print(f"  [SKIP] Already patched ({check_key}): {file_path}")
        return False
    if anchor not in text:
        raise RuntimeError(f"Anchor not found in {file_path}:\n{anchor}")
    eol = "\r\n" if "\r\n" in text else "\n"
    block = snippet.replace("\r\n", "\n").replace("\n", eol)
    if after:
        new_text = text.replace(anchor, anchor + eol + block, 1)
    else:
        new_text = text.replace(anchor, block + eol + anchor, 1)
    file_path.write_text(new_text, encoding="utf-8")
    print(f"  [OK  ] Patched: {file_path}")
    return True


def strip_marked_blocks(file_path: Path) -> bool:
    text = file_path.read_text(encoding="utf-8")
    if MARKER_BEGIN not in text:
        return False
    lines = text.splitlines(keepends=True)
    out = []
    skipping = False
    for line in lines:
        if MARKER_BEGIN in line:
            skipping = True
            continue
        if skipping:
            if MARKER_END in line:
                skipping = False
            continue
        out.append(line)
    file_path.write_text("".join(out), encoding="utf-8")
    print(f"  [OK  ] Reverted: {file_path}")
    return True


def apply_patches(ue_root: Path, xcross_root: Path) -> None:
    src_tc = xcross_root / "ue5-patch" / "UBT" / "WindowsCrossIOSToolChain.cs"
    dst_tc = ue_root / "Engine/Source/Programs/UnrealBuildTool/Platform/IOS/WindowsCrossIOSToolChain.cs"
    shutil.copy2(src_tc, dst_tc)
    print(f"  [OK  ] Copied: {dst_tc}")

    import subprocess
    clean_tp = Path(__file__).resolve().parent / "clean_sim_thirdparty.py"
    if clean_tp.exists():
        subprocess.run([sys.executable, str(clean_tp), "--ue-root", str(ue_root), "--xcross-root", str(xcross_root)], check=False)

    # 1) RemoteMac.cs: bypass remote Mac interception when XCodeCross local iOS is enabled
    remote_mac = ue_root / "Engine/Source/Programs/UnrealBuildTool/ToolChain/RemoteMac.cs"
    inject_once(
        remote_mac,
        "public static bool HandlesTargetPlatform(UnrealTargetPlatform Platform)\r\n\t\t{"
        if "\r\n" in remote_mac.read_text(encoding="utf-8")
        else "public static bool HandlesTargetPlatform(UnrealTargetPlatform Platform)\n\t\t{",
        "\t\t\t" + MARKER_BEGIN + "\n"
        "\t\t\tif (WindowsCrossIOSToolChain.IsEnabledForPlatform(Platform))\n"
        "\t\t\t{\n"
        "\t\t\t\treturn false;\n"
        "\t\t\t}\n"
        "\t\t\t" + MARKER_END,
        after=True,
    )

    # 2) ApplePlatformSDK.cs: allow Windows hosts with local XCodeCross SDK to pass manual SDK check
    apple_sdk = ue_root / "Engine/Source/Programs/UnrealBuildTool/Platform/Mac/ApplePlatformSDK.cs"
    inject_once(
        apple_sdk,
        "return Status;",
        "\t\t\t" + MARKER_BEGIN + "\n"
        "\t\t\tif (Status == SDKStatus.Invalid && WindowsCrossIOSToolChain.IsEnabled())\n"
        "\t\t\t{\n"
        "\t\t\t\tStatus = SDKStatus.Valid;\n"
        "\t\t\t}\n"
        "\t\t\t" + MARKER_END,
        after=False,
    )

    # 3) UEBuildIOS.cs: route CreateToolChain to WindowsCrossIOSToolChain & bypass Mac UEDeployIOS when enabled
    ue_build_ios = ue_root / "Engine/Source/Programs/UnrealBuildTool/Platform/IOS/UEBuildIOS.cs"
    inject_once(
        ue_build_ios,
        "return new IOSToolChain(Target, ProjectSettings, Options, Logger);",
        "\t\t\t" + MARKER_BEGIN + "\n"
        "\t\t\tif (WindowsCrossIOSToolChain.IsEnabledForPlatform(Target.Platform))\n"
        "\t\t\t{\n"
        "\t\t\t\treturn new WindowsCrossIOSToolChain(Target, ProjectSettings, Options, Logger);\n"
        "\t\t\t}\n"
        "\t\t\t" + MARKER_END,
        after=False,
    )

    # 3b) AppleToolChain.cs: allow Windows -ProjectFiles -XCodeProjectFiles without macOS xcode-select
    apple_tc = ue_root / "Engine/Source/Programs/UnrealBuildTool/ToolChain/AppleToolChain.cs"
    apple_tc_text = apple_tc.read_text(encoding="utf-8")
    sel_xcode_anchor = (
        "public static void SelectXcode(bool bVerbose, ILogger Logger)\r\n\t\t{"
        if "\r\n" in apple_tc_text
        else "public static void SelectXcode(bool bVerbose, ILogger Logger)\n\t\t{"
    )
    inject_once(
        apple_tc,
        sel_xcode_anchor,
        "\t\t\t" + MARKER_BEGIN + "\n"
        "\t\t\tif (WindowsCrossIOSToolChain.IsEnabled())\n"
        "\t\t\t{\n"
        "\t\t\t\t_XcodeDeveloperDir = DirectoryReference.Combine(WindowsCrossIOSToolChain.ResolveXCrossRoot()!, \"sdks\");\n"
        "\t\t\t\treturn;\n"
        "\t\t\t}\n"
        "\t\t\t" + MARKER_END,
        after=True,
        unique_tag="_XcodeDeveloperDir = DirectoryReference.Combine(WindowsCrossIOSToolChain.ResolveXCrossRoot()!, \"sdks\");",
    )
    apple_tc_text2 = apple_tc.read_text(encoding="utf-8")
    sel_sdk_anchor = (
        "private static string SelectSDK(DirectoryReference BaseSDKDir, string OSPrefix, bool bVerbose, ILogger Logger)\r\n\t\t{"
        if "\r\n" in apple_tc_text2
        else "private static string SelectSDK(DirectoryReference BaseSDKDir, string OSPrefix, bool bVerbose, ILogger Logger)\n\t\t{"
    )
    inject_once(
        apple_tc,
        sel_sdk_anchor,
        "\t\t\t" + MARKER_BEGIN + "\n"
        "\t\t\tif (WindowsCrossIOSToolChain.IsEnabled())\n"
        "\t\t\t{\n"
        "\t\t\t\tDirectoryReference XcRoot = WindowsCrossIOSToolChain.ResolveXCrossRoot()!;\n"
        "\t\t\t\tDirectoryReference LocalSdk = DirectoryReference.Combine(XcRoot, \"sdks\", $\"{OSPrefix}.sdk\");\n"
        "\t\t\t\tif (!DirectoryReference.Exists(LocalSdk))\n"
        "\t\t\t\t{\n"
        "\t\t\t\t\tLocalSdk = DirectoryReference.Combine(XcRoot, \"sdks\", \"iPhoneOS.sdk\");\n"
        "\t\t\t\t}\n"
        "\t\t\t\treturn WindowsCrossIOSToolChain.ReadSDKVersion(LocalSdk);\n"
        "\t\t\t}\n"
        "\t\t\t" + MARKER_END,
        after=True,
        unique_tag="return WindowsCrossIOSToolChain.ReadSDKVersion(LocalSdk);",
    )


    # 3c) STextBlock.cpp: Clang 21 overload ambiguity between TFuncPtr and LambdaType&&
    stb = ue_root / "Engine/Source/Runtime/Slate/Private/Widgets/Text/STextBlock.cpp"
    stb_text = stb.read_text(encoding="utf-8")
    if "[XCodeCross BEGIN] Clang 21" not in stb_text:
        lines = stb_text.splitlines(keepends=True)
        out = []
        in_reg = False
        marker_line = "\t// [XCodeCross BEGIN] Clang 21 disambiguates raw fn ptr from LambdaType&& ctor via stateless lambda\n"
        for line in lines:
            if "void STextBlock::PrivateRegisterAttributes(" in line:
                in_reg = True
            if in_reg and "SLATE_ADD_MEMBER_ATTRIBUTE_DEFINITION(" in line and "FInvalidation::GetInvalidation" in line:
                out.append(marker_line)
                line = line.replace(
                    "FInvalidation::GetInvalidationNoneIfSimpleTextMode",
                    "[](const SWidget& W) { return FInvalidation::GetInvalidationNoneIfSimpleTextMode(W); }",
                ).replace(
                    "FInvalidation::GetInvalidationPaintIfSimpleTextMode",
                    "[](const SWidget& W) { return FInvalidation::GetInvalidationPaintIfSimpleTextMode(W); }",
                )
            out.append(line)
        anchor_min = "\tSLATE_ADD_MEMBER_ATTRIBUTE_DEFINITION(AttributeInitializer, MinDesiredWidth, EInvalidateWidgetReason::Layout);"
        new_stb = "".join(out).replace(anchor_min, anchor_min + "\n\t// [XCodeCross END]")
        eol = "\r\n" if "\r\n" in stb_text else "\n"
        stb.write_text(new_stb.replace("\n", eol), encoding="utf-8")
        print(f"  [OK  ] Patched: {stb}")

    # 4) IOSPlatform.Automation.cs: invoke xcross-pack on Windows in Package() and xcross-deploy in Deploy()
    uat_ios = ue_root / "Engine/Source/Programs/AutomationTool/IOS/IOSPlatform.Automation.cs"
    uat_text = uat_ios.read_text(encoding="utf-8")
    uat_pkg_anchor = (
        "public override void Package(ProjectParams Params, DeploymentContext SC, int WorkingCL)\r\n\t{"
        if "\r\n" in uat_text
        else "public override void Package(ProjectParams Params, DeploymentContext SC, int WorkingCL)\n\t{"
    )
    inject_once(
        uat_ios,
        uat_pkg_anchor,
        "\t\t" + MARKER_BEGIN + "\n"
        "\t\tstring XCrossRoot = Environment.GetEnvironmentVariable(\"XCROSS_ROOT\");\n"
        "\t\tif (UnrealBuildTool.BuildHostPlatform.Current.Platform != UnrealTargetPlatform.Mac && !string.IsNullOrEmpty(XCrossRoot))\n"
        "\t\t{\n"
        "\t\t\tstring PackScript = Path.Combine(XCrossRoot, \"tools\", \"xcross-pack\", \"xcross_pack.py\");\n"
        "\t\t\tif (File.Exists(PackScript))\n"
        "\t\t\t{\n"
        "\t\t\t\tvar XCrossTargetCfg = SC.StageTargetConfigurations[0];\n"
        "\t\t\t\tstring ProjectIPA = MakeIPAFileName(XCrossTargetCfg, Params, SC, Params.Distribution);\n"
        "\t\t\t\tstring ExePath = Params.GetProjectExeForPlatform(TargetPlatformType).ToString();\n"
        "\t\t\t\tstring BinaryPath = CombinePaths(Path.GetDirectoryName(ExePath), SC.StageExecutables[0]);\n"
        "\t\t\t\tstring BundleId = Environment.GetEnvironmentVariable(\"XCROSS_BUNDLE_ID\") ?? (\"com.xcross.\" + Params.ShortProjectName.ToLowerInvariant());\n"
        "\t\t\t\tstring SdkDir = Environment.GetEnvironmentVariable(\"XCROSS_IOS_SDK\") ?? Path.Combine(XCrossRoot, \"sdks\", \"iPhoneOS.sdk\");\n"
        "\t\t\t\tstring TplDir = Path.Combine(XCrossRoot, \"templates\", \"ios-minimal\");\n"
        "\t\t\t\tstring PackOut = Path.Combine(SC.StageDirectory.FullName, \"_xcross_pack\");\n"
        "\t\t\t\tstring PackArgs = $\"\\\"{PackScript}\\\" --binary \\\"{BinaryPath}\\\" --app-name \\\"{Params.ShortProjectName}\\\" --bundle-id \\\"{BundleId}\\\" --out-dir \\\"{PackOut}\\\" --ipa-out \\\"{ProjectIPA}\\\" --sdk-dir \\\"{SdkDir}\\\" --template-dir \\\"{TplDir}\\\" --resource \\\"{SC.StageDirectory.FullName}\\\"\";\n"
        "\t\t\t\tstring P12 = Environment.GetEnvironmentVariable(\"XCROSS_P12_FILE\");\n"
        "\t\t\t\tstring P12PassFile = Environment.GetEnvironmentVariable(\"XCROSS_P12_PASSWORD_FILE\");\n"
        "\t\t\t\tstring Provision = Environment.GetEnvironmentVariable(\"XCROSS_MOBILEPROVISION\");\n"
        "\t\t\t\tif (!string.IsNullOrEmpty(Provision)) PackArgs += $\" --mobileprovision \\\"{Provision}\\\"\";\n"
        "\t\t\t\tif (!string.IsNullOrEmpty(P12)) { PackArgs += $\" --p12-file \\\"{P12}\\\"\"; if (!string.IsNullOrEmpty(P12PassFile)) PackArgs += $\" --p12-password-file \\\"{P12PassFile}\\\"\"; }\n"
        "\t\t\t\telse { PackArgs += \" --adhoc\"; }\n"
        "\t\t\t\tLogger.LogInformation(\"XCodeCross: Packaging IPA via {Script}\", PackScript);\n"
        "\t\t\t\tRunAndLog(CmdEnv, \"python\", PackArgs);\n"
        "\t\t\t\tbCreatedIPA = true;\n"
        "\t\t\t\treturn;\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t\t" + MARKER_END,
        after=True,
        unique_tag="XCodeCross: Packaging IPA",
    )

    uat_text2 = uat_ios.read_text(encoding="utf-8")
    uat_deploy_anchor = (
        "public override void Deploy(ProjectParams Params, DeploymentContext SC)\r\n\t{"
        if "\r\n" in uat_text2
        else "public override void Deploy(ProjectParams Params, DeploymentContext SC)\n\t{"
    )
    inject_once(
        uat_ios,
        uat_deploy_anchor,
        "\t\t" + MARKER_BEGIN + "\n"
        "\t\tstring XCrossRoot = Environment.GetEnvironmentVariable(\"XCROSS_ROOT\");\n"
        "\t\tif (UnrealBuildTool.BuildHostPlatform.Current.Platform != UnrealTargetPlatform.Mac && !string.IsNullOrEmpty(XCrossRoot))\n"
        "\t\t{\n"
        "\t\t\tstring DeployScript = Path.Combine(XCrossRoot, \"tools\", \"xcross-deploy\", \"xcross_deploy.py\");\n"
        "\t\t\tif (File.Exists(DeployScript))\n"
        "\t\t\t{\n"
        "\t\t\t\tUnrealTargetConfiguration TargetCfg = SC.StageTargetConfigurations[0];\n"
        "\t\t\t\tstring ProjectIPA = MakeIPAFileName(TargetCfg, Params, SC, true);\n"
        "\t\t\t\tstring DeployArgs = $\"\\\"{DeployScript}\\\" install \\\"{ProjectIPA}\\\"\";\n"
        "\t\t\t\tLogger.LogInformation(\"XCodeCross: Deploying IPA via {Script}\", DeployScript);\n"
        "\t\t\t\tRunAndLog(CmdEnv, \"python\", DeployArgs);\n"
        "\t\t\t\treturn;\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t\t" + MARKER_END,
        after=True,
        unique_tag="XCodeCross: Deploying IPA",
    )


def revert_patches(ue_root: Path) -> None:
    dst_tc = ue_root / "Engine/Source/Programs/UnrealBuildTool/Platform/IOS/WindowsCrossIOSToolChain.cs"
    if dst_tc.exists():
        dst_tc.unlink()
        print(f"  [OK  ] Removed: {dst_tc}")
    for rel in [
        "Engine/Source/Programs/UnrealBuildTool/ToolChain/RemoteMac.cs",
        "Engine/Source/Programs/UnrealBuildTool/ToolChain/AppleToolChain.cs",
        "Engine/Source/Programs/UnrealBuildTool/Platform/Mac/ApplePlatformSDK.cs",
        "Engine/Source/Programs/UnrealBuildTool/Platform/IOS/UEBuildIOS.cs",
        "Engine/Source/Programs/AutomationTool/IOS/IOSPlatform.Automation.cs",
        "Engine/Source/Runtime/Slate/Private/Widgets/Text/STextBlock.cpp",
    ]:
        strip_marked_blocks(ue_root / rel)


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply or revert XCodeCross UE 5.5.x UBT/UAT patches")
    parser.add_argument("--ue-root", required=True, type=Path)
    parser.add_argument("--xcross-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--revert", action="store_true")
    args = parser.parse_args()

    if args.revert:
        print(f"Reverting XCodeCross patches from {args.ue_root}...")
        revert_patches(args.ue_root)
    else:
        print(f"Applying XCodeCross patches to {args.ue_root}...")
        apply_patches(args.ue_root, args.xcross_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
