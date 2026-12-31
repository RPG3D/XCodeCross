using System;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;
using EpicGames.Core;
using Microsoft.Extensions.Logging;
using UnrealBuildBase;

namespace UnrealBuildTool;

internal sealed class ExtractIOSFrameworkMode : IToolMode<ExtractIOSFrameworkMode>
{
    public static string Name => "ExtractIOSFramework";
    public static ToolModeOptions Options => ToolModeOptions.None;

    internal static DirectoryReference CacheDirectory(DirectoryReference root, FileReference archive)
    {
        // Two plugins may supply archives with identical filenames.
        byte[] path = Encoding.UTF8.GetBytes(archive.FullName.ToUpperInvariant());
        return DirectoryReference.Combine(root, Convert.ToHexString(SHA256.HashData(path))[..16]);
    }

    // The cached graph includes both the selected XCFramework slice and the list of outputs.
    // A changed archive must regenerate that graph before UBT checks individual actions.
    internal static bool ArchivesAreCurrent(TargetMakefile makefile)
    {
        foreach (IExternalAction action in makefile.Actions)
        {
            if (action.CommandDescription != Name)
            {
                continue;
            }
            FileItem zip = action.PrerequisiteItems.Single(item => item.Location.HasExtension(".zip"));
            if (!File.Exists(zip.AbsolutePath))
            {
                return false;
            }
            using FileStream stream = File.OpenRead(zip.AbsolutePath);
            if (Convert.ToHexString(SHA256.HashData(stream)) != action.CommandVersion)
            {
                return false;
            }
        }
        return true;
    }

    public Task<int> ExecuteAsync(CommandLineArguments arguments, ILogger logger)
    {
        FileReference zip = arguments.GetFileReference("-Archive=");
        DirectoryReference root = arguments.GetDirectoryReference("-CacheRoot=");
        string digest = arguments.GetString("-Digest=");
        arguments.CheckAllArgumentsUsed();

        using FileStream stream = File.OpenRead(zip.FullName);
        if (Convert.ToHexString(SHA256.HashData(stream)) != digest)
        {
            throw new BuildException($"Framework archive changed during the build: {zip}");
        }

        string cache = CacheDirectory(root, zip).FullName;
        string staging = cache + "." + Guid.NewGuid().ToString("N");
        string previous = staging + ".previous";
        try
        {
            stream.Position = 0;
            ZipFile.ExtractToDirectory(stream, staging);
            string bundle = Path.Combine(staging, zip.GetFileNameWithoutExtension());
            if (!Directory.Exists(bundle))
            {
                throw new BuildException($"Expected a top-level '{Path.GetFileName(bundle)}' directory in {zip}");
            }

            // ZIP timestamps may predate the archive. Give the action's outputs one build time.
            DateTime now = DateTime.UtcNow;
            foreach (string file in Directory.EnumerateFiles(staging, "*", SearchOption.AllDirectories))
            {
                File.SetLastWriteTimeUtc(file, now);
            }
            File.WriteAllText(Path.Combine(staging, digest + ".extracted"), zip.FullName);

            // UBT may have pre-created output directories. Swap the entire tree to drop stale files.
            if (Directory.Exists(cache))
            {
                Directory.Move(cache, previous);
            }
            try
            {
                Directory.Move(staging, cache);
            }
            catch
            {
                if (Directory.Exists(previous) && !Directory.Exists(cache))
                {
                    Directory.Move(previous, cache);
                }
                throw;
            }
            if (Directory.Exists(previous))
            {
                Directory.Delete(previous, recursive: true);
            }
        }
        finally
        {
            if (Directory.Exists(staging))
            {
                Directory.Delete(staging, recursive: true);
            }
        }
        return Task.FromResult(0);
    }
}
