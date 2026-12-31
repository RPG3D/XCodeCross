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
    # The sidecar owns archive extraction and remaps UBT's framework paths to the project cache.
    toolchain = "class WindowsCrossIOSToolChain : ClangToolChain"
    source = replace_once(source, toolchain, "partial " + toolchain)
    for env in ("CompileEnvironment", "LinkEnvironment"):
        lookup = f"Framework.GetFrameworkDirectory({env}.Platform, {env}.Architecture, Logger)"
        source = replace_once(source, lookup, f"LocalFrameworkDirectory(Framework, {env}.Platform, {env}.Architecture)")
    loop = "foreach (UEBuildFramework Framework in LinkEnvironment.AdditionalFrameworks)\n\t\t\t{"
    source = replace_once(source, loop, """LinkAction.PrerequisiteItems.UnionWith(FrameworkPrerequisites(LinkEnvironment.AdditionalFrameworks,
                LinkEnvironment.Platform, LinkEnvironment.Architecture, Graph));
            """ + loop + """
                if (!Framework.bLinkFramework && !LinkEnvironment.WeakFrameworks.Contains(Framework.Name)
                    && !LinkEnvironment.Frameworks.Contains(Framework.Name))
                {
                    continue;
                }""")
    # Copy + PublicWeakFrameworks needs a search path but must remain a weak import.
    strong = 'LinkArgs.Add("-framework");\n\t\t\t\tLinkArgs.Add(Framework.Name);'
    source = replace_once(source, strong, """if (Framework.bLinkFramework)
                {
                    LinkArgs.Add("-framework");
                    LinkArgs.Add(Framework.Name);
                }""")
    objc = 'LinkArgs.Add("-ObjC");'
    source = replace_once(source, objc, objc + r'''
            // XCodeCross UE 5.9: precompiled Swift objects and external LLD.
            string ld = Environment.GetEnvironmentVariable("XCROSS_LD64")!;
            LinkArgs.Add("--ld-path=\"" + ld.Replace('\\', '/') + "\"");
            LinkArgs.Add("-L\"" + DeviceSDKDir.FullName.Replace('\\', '/') + "/usr/lib/swift\"");''')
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
    # In 5.9 -NoUBTMakefiles disables parallel preloading, but LoadMakefile can still
    # reuse a graph whose extraction actions describe an earlier version of a ZIP.
    insert("System/TargetMakefile.cs",
           "public static bool IsValidForSourceFiles(TargetMakefile Makefile, FileReference? ProjectFile, "
           "UnrealTargetPlatform Platform, ISourceFileWorkingSet WorkingSet, ILogger Logger, out string? ReasonNotLoaded)",
           """if (LocalIOSPlatformSDK.Enabled && Platform == UnrealTargetPlatform.IOS &&
                !ExtractIOSFrameworkMode.ArchivesAreCurrent(Makefile))
            {
                ReasonNotLoaded = "iOS framework archive changed";
                return false;
            }""")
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
