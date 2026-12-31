using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Security.Cryptography;
using EpicGames.Core;
using UnrealBuildBase;

namespace UnrealBuildTool;

// Compiled into the UE 5.9 sidecar only. The original toolchain template stays usable on UE 5.5.
partial class WindowsCrossIOSToolChain
{
    private readonly Dictionary<DirectoryReference, FileItem> _frameworkTokens = new();

    private DirectoryReference FrameworkCacheRoot(UnrealTargetPlatform platform, UnrealArch arch)
    {
        DirectoryReference root = ProjectFile?.Directory ?? DirectoryReference.Combine(XCrossRoot, "out", "ue59-local");
        return DirectoryReference.Combine(root, "Intermediate", "XCodeCross", "Frameworks", platform.ToString(), arch.ToString());
    }

    private DirectoryReference? LocalFrameworkDirectory(UEBuildFramework framework, UnrealTargetPlatform platform, UnrealArch arch)
    {
        DirectoryReference? directory = framework.GetFrameworkDirectory(platform, arch, Logger);
        if (directory == null || framework.ZipFile == null)
        {
            return directory;
        }

        // Keep UBT's platform-specific XCFramework variant relative to the archive root.
        DirectoryReference cache = ExtractIOSFrameworkMode.CacheDirectory(FrameworkCacheRoot(platform, arch), framework.ZipFile);
        string relative = directory.MakeRelativeTo(framework.ZipOutputDirectory!);
        return DirectoryReference.Combine(cache, framework.ZipFile.GetFileNameWithoutExtension(), relative);
    }

    // Clang builds its single-file template with a throwaway graph inside CompileCPPFile.
    // Register dependencies on the real graph before handing either path to Clang.
    public override void CreateSpecificFileAction(CppCompileEnvironment environment, DirectoryReference sourceDir,
        DirectoryReference outputDir, IActionGraphBuilder graph)
    {
        base.CreateSpecificFileAction(WithFrameworks(environment, graph), sourceDir, outputDir, graph);
    }

    protected override CPPOutput CompileCPPFiles(CppCompileEnvironment environment, IEnumerable<FileItem> inputs,
        DirectoryReference outputDir, string moduleName, IActionGraphBuilder graph)
    {
        return base.CompileCPPFiles(WithFrameworks(environment, graph), inputs, outputDir, moduleName, graph);
    }

    private CppCompileEnvironment WithFrameworks(CppCompileEnvironment environment, IActionGraphBuilder graph)
    {
        var linked = environment.AdditionalFrameworks.Where(f => f.bLinkFramework && f.ZipFile != null);
        if (!linked.Any())
        {
            return environment;
        }
        CppCompileEnvironment copy = new(environment);
        copy.AdditionalPrerequisites.AddRange(FrameworkPrerequisites(linked, copy.Platform, copy.Architecture, graph));
        return copy;
    }

    private IEnumerable<FileItem> FrameworkPrerequisites(IEnumerable<UEBuildFramework> frameworks,
        UnrealTargetPlatform platform, UnrealArch arch, IActionGraphBuilder graph)
    {
        foreach (UEBuildFramework framework in frameworks)
        {
            if (framework.ZipFile is not FileReference zip)
            {
                continue;
            }

            DirectoryReference root = FrameworkCacheRoot(platform, arch);
            DirectoryReference cache = ExtractIOSFrameworkMode.CacheDirectory(root, zip);
            FileItem? token;
            lock (_frameworkTokens)
            {
                if (!_frameworkTokens.TryGetValue(cache, out token))
                {
                    token = CreateExtractionAction(graph, root, cache, zip);
                    _frameworkTokens.Add(cache, token);
                }
            }
            yield return token;
        }
    }

    private static FileItem CreateExtractionAction(IActionGraphBuilder graph, DirectoryReference root,
        DirectoryReference cache, FileReference zip)
    {
        using FileStream stream = File.OpenRead(zip.FullName);
        string digest = Convert.ToHexString(SHA256.HashData(stream));
        FileItem token = FileItem.GetItemByFileReference(FileReference.Combine(cache, digest + ".extracted"));
        Action extract = graph.CreateRecursiveAction<ExtractIOSFrameworkMode>(ActionType.BuildProject,
            $"-Archive=\"{zip.FullName}\" -CacheRoot=\"{root.FullName}\" -Digest={digest}");
        extract.StatusDescription = zip.GetFileName();
        extract.CommandVersion = digest;
        // Recursive UBT actions include a new session id each run. The digest and prerequisites
        // track changes even if an SDK update preserves the ZIP timestamp.
        extract.bUseActionHistory = false;
        extract.PrerequisiteItems.Add(FileItem.GetItemByFileReference(zip));
        extract.PrerequisiteItems.Add(FileItem.GetItemByFileReference(Unreal.UnrealBuildToolDllPath));
        extract.ProducedItems.Add(token);
        extract.DeleteItems.Add(token);

        // Also detect individual missing headers and binaries when the completion token survives.
        stream.Position = 0;
        using ZipArchive archive = new(stream, ZipArchiveMode.Read);
        foreach (ZipArchiveEntry entry in archive.Entries)
        {
            if (entry.Name.Length == 0)
            {
                continue;
            }
            FileReference output = FileReference.Combine(cache, entry.FullName);
            if (!output.IsUnderDirectory(cache))
            {
                throw new BuildException($"Invalid path '{entry.FullName}' in {zip}");
            }
            extract.ProducedItems.Add(FileItem.GetItemByFileReference(output));
        }
        return token;
    }
}
