using System;
using System.IO;
using Microsoft.Extensions.Logging;
using EpicGames.Core;

// This assembly identity is required by UE5Rules.dll in the 5.9 CL 61469031 installation.
[assembly: System.Reflection.AssemblyVersion("5.8.0.0")]

namespace UnrealBuildTool
{
    // The installed configuration lists wasm64 even when its platform sources are absent.
    public partial struct UnrealArch
    {
        public static UnrealArch Wasm64 { get; } = FindOrAddByName("wasm64", bIsX64: false);
    }

    internal class LocalIOSPlatformSDK : ApplePlatformSDK
    {
        public LocalIOSPlatformSDK(ILogger logger) : base(logger) { }

        public static bool Enabled => OperatingSystem.IsWindows() &&
            Environment.GetEnvironmentVariable("XCROSS_LOCAL_IOS") == "1" &&
            !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("XCROSS_UE_ROOT"));

        // Validate local compilation inputs instead of relying on the Windows iTunes version.
        protected override SDKStatus HasRequiredManualSDKInternal()
        {
            if (!Enabled) return base.HasRequiredManualSDKInternal();
            string? sdk = Environment.GetEnvironmentVariable("XCROSS_IOS_SDK");
            string? rt = Environment.GetEnvironmentVariable("XCROSS_DARWIN_RT");
            string? root = Environment.GetEnvironmentVariable("XCROSS_ROOT");
            return sdk != null && rt != null && root != null &&
                File.Exists(Path.Combine(sdk, "SDKSettings.json")) &&
                File.Exists(Path.Combine(sdk, "usr/lib/libSystem.tbd")) &&
                File.Exists(Path.Combine(rt, "libclang_rt.ios.a")) &&
                File.Exists(Path.Combine(root, "bin/xcross-cxx.exe")) &&
                File.Exists(Environment.GetEnvironmentVariable("XCROSS_LD64"))
                ? SDKStatus.Valid : SDKStatus.Invalid;
        }
    }
}
