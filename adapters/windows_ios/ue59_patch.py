"""Generate only local C# overrides. Never write to Engine or ue5-patch."""
from common import ROOT


def replace_once(source, marker, replacement):
    count = source.count(marker)
    if count != 1:
        raise ValueError(f"Unexpected UE/XCodeCross source revision: {marker!r} matched {count} times")
    return source.replace(marker, replacement, 1)


def adapt_toolchain(source):
    # UE 5.9 moved the link roots onto LinkEnvironment.
    source = replace_once(source, "LinkAction.RootPaths.AddRange(GetEnvironmentBasePaths(LinkEnvironment));",
                          "LinkAction.RootPaths = LinkEnvironment.RootPaths;")
    source = replace_once(source, "RuntimePlatform.IsWindows", "OperatingSystem.IsWindows()")
    # Match the installed Apple engine's C++ mangling and calling convention.
    flags = 'Arguments.Add("-fpascal-strings");'
    source = replace_once(source, flags, flags + '\n\t\t\tArguments.Add("-fclang-abi-compat=4");')
    # A copy-only embedded framework must not become a strong import.
    loop = "foreach (UEBuildFramework Framework in LinkEnvironment.AdditionalFrameworks)"
    source = replace_once(source, loop, loop.replace("AdditionalFrameworks", "AdditionalFrameworks.Where(f => f.bLinkFramework)"))
    objc = 'LinkArgs.Add("-ObjC");'
    source = replace_once(source, objc, objc + r'''
            // XCodeCross UE 5.9: precompiled Swift objects, weak MarketplaceKit, optional external LLD.
            string ld = Environment.GetEnvironmentVariable("XCROSS_LD64")!;
            string fw = Environment.GetEnvironmentVariable("XCROSS_MARKETPLACE_DIR")!;
            LinkArgs.Add("--ld-path=\"" + ld.Replace('\\', '/') + "\"");
            LinkArgs.Add("-L\"" + DeviceSDKDir.FullName.Replace('\\', '/') + "/usr/lib/swift\"");
            LinkArgs.Add("-F\"" + fw.Replace('\\', '/') + "\"");''')
    # Put Launch before archives to avoid pulling the example main from libOpus.a.
    start = source.index("foreach (FileItem InputFile in LinkEnvironment.InputFiles)",
                         source.index("if (LinkEnvironment.bCreateMapFile)"))
    end = source.index("string ExtraFlags", start)
    objects = source[start:end]
    source = source[:start] + source[end:]
    anchor = "foreach (DirectoryReference LibraryPath in LinkEnvironment.SystemLibraryPaths)"
    return replace_once(source, anchor, objects + anchor)


def overrides(ubt, dest):
    generated = {}

    def read(name):
        return (ubt / name).read_text(encoding="utf-8-sig")

    def insert(name, method, body):
        marker = method + "\n\t\t{"
        generated[ubt / name] = replace_once(read(name), marker, marker +
            "\n\t\t\t// XCodeCross: local iOS sidecar only.\n\t\t\t" + body)

    insert("Platform/Apple/RemoteMac.cs",
           "public static bool HandlesTargetPlatform(UnrealTargetPlatform Platform)",
           "if (LocalIOSPlatformSDK.Enabled && Platform == UnrealTargetPlatform.IOS) return false;")
    insert("Platform/Apple/ApplePlatformSDK.cs",
           "private static DirectoryReference? GetDeveloperDir()",
           'if (LocalIOSPlatformSDK.Enabled) return new DirectoryReference(Environment.GetEnvironmentVariable("XCROSS_IOS_SDK")!).ParentDirectory;')
    # UBT launches a second copy in WriteMetadata mode without -RootDirectory.
    insert("UnrealBuildTool.cs", "private static int Main(string[] ArgumentsArray)",
           'if (LocalIOSPlatformSDK.Enabled) Unreal.LocationOverride.RootDirectory = new DirectoryReference(Environment.GetEnvironmentVariable("XCROSS_UE_ROOT")!);')
    name = "Platform/IOS/UEBuildIOS.cs"
    factory = "return new IOSToolChain(Target, ProjectSettings, Options, Logger);"
    src = replace_once(read(name), factory, """// XCodeCross: leave other Apple platforms on their original toolchain.
            if (LocalIOSPlatformSDK.Enabled && Target.Platform == UnrealTargetPlatform.IOS)
                return new WindowsCrossIOSToolChain(Target, ProjectSettings, Options, Logger);
            """ + factory)
    generated[ubt / name] = replace_once(src,
        "ApplePlatformSDK SDK = new ApplePlatformSDK(Logger);",
        "ApplePlatformSDK SDK = new LocalIOSPlatformSDK(Logger); // XCodeCross sidecar")
    tool = ROOT / "ue5-patch/UBT/WindowsCrossIOSToolChain.cs"
    generated[tool] = adapt_toolchain(tool.read_text(encoding="utf-8-sig"))
    dest.mkdir(parents=True, exist_ok=True)
    for original, text in generated.items():
        (dest / original.name).write_text(text, encoding="utf-8")
    return {original: dest / original.name for original in generated}
