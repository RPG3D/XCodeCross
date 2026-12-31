// Copyright XCodeCross Contributors. Native Windows -> iOS ARM64 Clang/LLD ToolChain for UE 5.5.
// Inherits directly from ClangToolChain (NOT AppleToolChain/IOSToolChain) to stay 100% native Win32:
//   - Zero WSL2 / 9P overhead, zero /bin/sh -c or xcode-select invocations
//   - Native Windows NTFS response files (@rsp) and -MD -MF dependency files (.d)
//   - Drives LLVM 21+ clang++ (-fuse-ld=lld) + llvm-ar (--format=darwin) via xcross-driver

using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using EpicGames.Core;
using Microsoft.Extensions.Logging;
using UnrealBuildBase;

namespace UnrealBuildTool
{
	class WindowsCrossIOSToolChain : ClangToolChain
	{
		private sealed class WindowsCrossToolChainInfo : ClangToolChainInfo
		{
			public WindowsCrossToolChainInfo(DirectoryReference BasePath, FileReference Clang, FileReference Archiver, ILogger Logger)
				: base(BasePath, Clang, Archiver, Logger)
			{
			}

			protected override string QueryArchiverVersionString() => ClangVersionString;
		}

		private readonly ReadOnlyTargetRules? Target;
		private readonly IOSProjectSettings ProjectSettings;
		private readonly DirectoryReference XCrossRoot;
		private readonly DirectoryReference DeviceSDKDir;
		private readonly string DeviceSDKVersion;
		private readonly DirectoryReference? SimSDKDir;
		private readonly string SimSDKVersion;

		public static bool IsEnabled()
		{
			if (!RuntimePlatform.IsWindows)
			{
				return false;
			}
			string? Flag = Environment.GetEnvironmentVariable("XCROSS_LOCAL_IOS");
			if (!String.IsNullOrEmpty(Flag) && (Flag == "0" || Flag.Equals("false", StringComparison.OrdinalIgnoreCase)))
			{
				return false;
			}
			if (!String.IsNullOrEmpty(Flag) && (Flag == "1" || Flag.Equals("true", StringComparison.OrdinalIgnoreCase)))
			{
				return ResolveXCrossRoot() != null;
			}
			// Auto-enable when XCROSS_ROOT or XCROSS_IOS_SDK is explicitly set on Windows
			return ResolveXCrossRoot() != null;
		}

		public static bool IsEnabledForPlatform(UnrealTargetPlatform Platform)
		{
			return Platform == UnrealTargetPlatform.IOS && IsEnabled();
		}

		public static DirectoryReference? ResolveXCrossRoot()
		{
			string? RootEnv = Environment.GetEnvironmentVariable("XCROSS_ROOT");
			if (!String.IsNullOrEmpty(RootEnv) && Directory.Exists(RootEnv))
			{
				return new DirectoryReference(RootEnv);
			}
			string? SdkEnv = Environment.GetEnvironmentVariable("XCROSS_IOS_SDK");
			if (!String.IsNullOrEmpty(SdkEnv) && Directory.Exists(SdkEnv))
			{
				DirectoryInfo? Parent = Directory.GetParent(SdkEnv)?.Parent;
				if (Parent != null && File.Exists(Path.Combine(Parent.FullName, "bin", "xcross-cxx.exe")))
				{
					return new DirectoryReference(Parent.FullName);
				}
			}
			return null;
		}

		private static DirectoryReference ResolveSDKDir(DirectoryReference Root)
		{
			string? SdkEnv = Environment.GetEnvironmentVariable("XCROSS_IOS_SDK");
			if (!String.IsNullOrEmpty(SdkEnv) && Directory.Exists(SdkEnv))
			{
				return new DirectoryReference(SdkEnv);
			}
			DirectoryReference DefaultSdk = DirectoryReference.Combine(Root, "sdks", "iPhoneOS.sdk");
			if (!DirectoryReference.Exists(DefaultSdk))
			{
				throw new BuildException($"XCodeCross iPhoneOS.sdk not found at '{DefaultSdk}'. Set XCROSS_IOS_SDK or extract SDK first.");
			}
			return DefaultSdk;
		}

		private static DirectoryReference? ResolveSimSDKDir(DirectoryReference Root)
		{
			string? SdkEnv = Environment.GetEnvironmentVariable("XCROSS_IOSSIM_SDK");
			if (!String.IsNullOrEmpty(SdkEnv) && Directory.Exists(SdkEnv))
			{
				return new DirectoryReference(SdkEnv);
			}
			DirectoryReference DefaultSimSdk = DirectoryReference.Combine(Root, "sdks", "iPhoneSimulator.sdk");
			if (DirectoryReference.Exists(DefaultSimSdk))
			{
				return DefaultSimSdk;
			}
			return null;
		}

		private DirectoryReference GetSDKDir(UnrealArch Architecture)
		{
			if (Architecture == UnrealArch.IOSSimulator)
			{
				if (SimSDKDir == null)
				{
					throw new BuildException($"XCodeCross iPhoneSimulator.sdk not found under '{DirectoryReference.Combine(XCrossRoot, "sdks", "iPhoneSimulator.sdk")}'. Extract iPhoneSimulator.sdk or set XCROSS_IOSSIM_SDK.");
				}
				return SimSDKDir;
			}
			return DeviceSDKDir;
		}

		private string GetSDKVersionForArch(UnrealArch Architecture)
		{
			return Architecture == UnrealArch.IOSSimulator ? SimSDKVersion : DeviceSDKVersion;
		}

		public static string ReadSDKVersion(DirectoryReference SdkPath)
		{
			FileReference SettingsJson = FileReference.Combine(SdkPath, "SDKSettings.json");
			if (FileReference.Exists(SettingsJson))
			{
				try
				{
					using JsonDocument Doc = JsonDocument.Parse(File.ReadAllText(SettingsJson.FullName));
					if (Doc.RootElement.TryGetProperty("Version", out JsonElement VerEl) && VerEl.ValueKind == JsonValueKind.String)
					{
						string? Ver = VerEl.GetString();
						if (!String.IsNullOrEmpty(Ver))
						{
							return Ver;
						}
					}
				}
				catch
				{
					// Fallback below
				}
			}
			return "17.5";
		}

		public WindowsCrossIOSToolChain(ReadOnlyTargetRules? Target, IOSProjectSettings InProjectSettings, ClangToolChainOptions ToolchainOptions, ILogger InLogger)
			: base(ToolchainOptions, InLogger)
		{
			this.Target = Target;
			ProjectFile = Target?.ProjectFile;
			ProjectSettings = InProjectSettings;

			XCrossRoot = ResolveXCrossRoot()
				?? throw new BuildException("XCROSS_ROOT is not set. Point XCROSS_ROOT to your XCodeCross directory.");
			DeviceSDKDir = ResolveSDKDir(XCrossRoot);
			DeviceSDKVersion = ReadSDKVersion(DeviceSDKDir);
			SimSDKDir = ResolveSimSDKDir(XCrossRoot);
			SimSDKVersion = SimSDKDir != null ? ReadSDKVersion(SimSDKDir) : DeviceSDKVersion;

			bool bIsSimTarget = Target?.Architecture == UnrealArch.IOSSimulator;
			DirectoryReference ActiveSdk = bIsSimTarget && SimSDKDir != null ? SimSDKDir : DeviceSDKDir;
			string ActiveVer = bIsSimTarget ? SimSDKVersion : DeviceSDKVersion;

			Logger.LogInformation("XCodeCross: Using Native Windows -> {Plat} ARM64 toolchain (Root={Root}, SDK={Sdk}, SDKVer={Ver})",
				bIsSimTarget ? "iOS Simulator" : "iOS", XCrossRoot.FullName, ActiveSdk.FullName, ActiveVer);
		}

		protected override ClangToolChainInfo GetToolChainInfo()
		{
			FileReference CompilerPath = FileReference.Combine(XCrossRoot, "bin", "xcross-cxx.exe");
			FileReference ArchiverPath = FileReference.Combine(XCrossRoot, "bin", "xcross-libtool.exe");
			if (!FileReference.Exists(CompilerPath))
			{
				throw new BuildException($"XCodeCross compiler driver not found at '{CompilerPath}'.");
			}
			return new WindowsCrossToolChainInfo(XCrossRoot, CompilerPath, ArchiverPath, Logger);
		}

		public override string GetSDKVersion() => Target?.Architecture == UnrealArch.IOSSimulator ? SimSDKVersion : DeviceSDKVersion;

		private string GetTargetTriple(UnrealArch Architecture)
		{
			string ArchName = Architecture.AppleName;
			string Suffix = (Architecture == UnrealArch.IOSSimulator) ? "-simulator" : "";
			return $"{ArchName}-apple-ios{ProjectSettings.RuntimeVersion}{Suffix}";
		}

		protected override string EscapePreprocessorDefinition(string Definition)
		{
			return Definition.Contains('"') ? Definition.Replace("\"", "\\\"") : Definition;
		}

		protected override void GetCppStandardCompileArgument(CppCompileEnvironment CompileEnvironment, List<string> Arguments)
		{
			if (CompileEnvironment.bEnableObjCAutomaticReferenceCounting)
			{
				Arguments.Add("-fobjc-arc");
			}
			base.GetCppStandardCompileArgument(CompileEnvironment, Arguments);
		}

		protected override void GetCompileArguments_CPP(CppCompileEnvironment CompileEnvironment, List<string> Arguments)
		{
			// UE5 compiles all Apple platform .cpp files as Objective-C++
			Arguments.Add("-x objective-c++");
			GetCppStandardCompileArgument(CompileEnvironment, Arguments);
			Arguments.Add("-stdlib=libc++");
		}

		protected override void GetCompileArguments_MM(CppCompileEnvironment CompileEnvironment, List<string> Arguments)
		{
			Arguments.Add("-x objective-c++");
			GetCppStandardCompileArgument(CompileEnvironment, Arguments);
			Arguments.Add("-stdlib=libc++");
		}

		protected override void GetCompileArguments_M(CppCompileEnvironment CompileEnvironment, List<string> Arguments)
		{
			Arguments.Add("-x objective-c");
			GetCStandardCompileArgument(CompileEnvironment, Arguments);
			Arguments.Add("-stdlib=libc++");
		}

		protected override void GetCompileArguments_PCH(CppCompileEnvironment CompileEnvironment, List<string> Arguments)
		{
			Arguments.Add("-x objective-c++-header");
			GetCppStandardCompileArgument(CompileEnvironment, Arguments);
			Arguments.Add("-stdlib=libc++");
			Arguments.Add("-fpch-instantiate-templates");
		}

		protected override void GetCompileArguments_WarningsAndErrors(CppCompileEnvironment CompileEnvironment, List<string> Arguments)
		{
			base.GetCompileArguments_WarningsAndErrors(CompileEnvironment, Arguments);

			Arguments.Add("-Wno-unknown-warning-option");
			Arguments.Add("-Wno-nonportable-include-path");
			Arguments.Add("-Wno-range-loop-analysis");
			Arguments.Add("-Wno-single-bit-bitfield-constant-conversion");
			Arguments.Add("-Wno-unused-command-line-argument");
			// Upstream LLVM 21+ introduces stricter warnings than Xcode 15/16 Clang 16/17 used by UE 5.5
			if (Environment.GetEnvironmentVariable("XCROSS_STRICT_WERROR") != "1")
			{
				Arguments.Add("-Wno-error");
			}
		}

		protected override void GetCompileArguments_Optimizations(CppCompileEnvironment CompileEnvironment, List<string> Arguments)
		{
			base.GetCompileArguments_Optimizations(CompileEnvironment, Arguments);

			if (CompileEnvironment.bOptimizeCode)
			{
				if (CompileEnvironment.OptimizationLevel == OptimizationMode.Size)
				{
					Arguments.Add("-Oz");
				}
				else if (CompileEnvironment.OptimizationLevel == OptimizationMode.SizeAndSpeed)
				{
					Arguments.Add("-Os");
					if (CompileEnvironment.Architecture == UnrealArch.Arm64)
					{
						Arguments.Add("-moutline");
					}
				}
				else
				{
					Arguments.Add("-O3");
				}
			}
			else
			{
				Arguments.Add("-O0");
			}

			if (CompileEnvironment.bAllowLTCG)
			{
				Arguments.Add("-flto");
			}
		}

		protected override void GetCompileArguments_Debugging(CppCompileEnvironment CompileEnvironment, List<string> Arguments)
		{
			base.GetCompileArguments_Debugging(CompileEnvironment, Arguments);

			if (CompileEnvironment.bCreateDebugInfo)
			{
				Arguments.Add("-gdwarf-4");
				if (CompileEnvironment.bDebugLineTablesOnly)
				{
					Arguments.Add("-gline-tables-only");
				}
			}

			Arguments.Add("-fvisibility=hidden");
			Arguments.Add("-fvisibility-inlines-hidden");
		}

		protected override void GetCompileArguments_Global(CppCompileEnvironment CompileEnvironment, List<string> Arguments)
		{
			base.GetCompileArguments_Global(CompileEnvironment, Arguments);

			Arguments.Add(GetRTTIFlag(CompileEnvironment));
			Arguments.Add("-fmessage-length=0");
			Arguments.Add("-fpascal-strings");
			Arguments.Add($"--target={GetTargetTriple(CompileEnvironment.Architecture)}");
			Arguments.Add($"-isysroot \"{NormalizeCommandLinePath(GetSDKDir(CompileEnvironment.Architecture))}\"");
			Arguments.Add("-DUE_USE_SWIFT_UI_MAIN=0");

			if (CompileEnvironment.Configuration == CppConfiguration.Shipping)
			{
				Arguments.Add("-ffunction-sections");
				Arguments.Add("-fdata-sections");
				Arguments.Add("-fno-unwind-tables");
				Arguments.Add("-fno-asynchronous-unwind-tables");
				if (!CompileEnvironment.bPGOProfile)
				{
					Arguments.Add("-fno-use-cxa-atexit");
				}
			}

			foreach (UEBuildFramework Framework in CompileEnvironment.AdditionalFrameworks)
			{
				if (Framework.bLinkFramework)
				{
					DirectoryReference? FrameworkDirectory = Framework.GetFrameworkDirectory(CompileEnvironment.Platform, CompileEnvironment.Architecture, Logger);
					if (FrameworkDirectory != null)
					{
						string FrameworkDir = FrameworkDirectory.FullName;
						if (FrameworkDir.EndsWith(".framework", StringComparison.OrdinalIgnoreCase))
						{
							FrameworkDir = Path.GetDirectoryName(FrameworkDir)!;
						}
						Arguments.Add($"-F\"{NormalizeCommandLinePath(new DirectoryReference(FrameworkDir))}\"");
					}
				}
			}
		}

		protected override FileItem GetCompileArguments_FileType(CppCompileEnvironment CompileEnvironment, FileItem SourceFile, DirectoryReference OutputDir, List<string> Arguments, Action CompileAction, CPPOutput CompileResult)
		{
			FileItem TargetFile = base.GetCompileArguments_FileType(CompileEnvironment, SourceFile, OutputDir, Arguments, CompileAction, CompileResult);

			string Extension = Path.GetExtension(SourceFile.AbsolutePath).ToUpperInvariant();
			if (!Extension.Equals(".C") && !Extension.Equals(".SWIFT"))
			{
				Arguments.Add(CompileEnvironment.bEnableObjCExceptions ? "-fobjc-exceptions" : "-fno-objc-exceptions");
			}

			return TargetFile;
		}

		protected override Action CompileCPPFile(CppCompileEnvironment CompileEnvironment, FileItem SourceFile, DirectoryReference OutputDir, string ModuleName, IActionGraphBuilder Graph, IReadOnlyCollection<string> GlobalArguments, CPPOutput Result)
		{
			if (SourceFile.HasExtension(".swift"))
			{
				throw new BuildException($"XCodeCross MVP does not support compiling Swift source '{SourceFile.AbsolutePath}' on Windows. Disable the Swift-dependent plugin for cross-compilation.");
			}

			Action CompileAction = base.CompileCPPFile(CompileEnvironment, SourceFile, OutputDir, ModuleName, Graph, GlobalArguments, Result);
			// Disable UBA for initial cross-compile stability (can be enabled once validated)
			CompileAction.bCanExecuteInUBA = false;
			CompileAction.bCanExecuteRemotely = false;
			return CompileAction;
		}

		public override CppCompileEnvironment CreateSharedResponseFile(CppCompileEnvironment CompileEnvironment, FileReference OutResponseFile, IActionGraphBuilder Graph)
		{
			return CompileEnvironment;
		}

		public override FileItem LinkFiles(LinkEnvironment LinkEnvironment, bool bBuildImportLibraryOnly, IActionGraphBuilder Graph)
		{
			FileItem OutputFile = FileItem.GetItemByFileReference(LinkEnvironment.OutputFilePath);

			Action LinkAction = Graph.CreateAction(ActionType.Link);
			LinkAction.WorkingDirectory = Unreal.EngineSourceDirectory;
			LinkAction.RootPaths.AddRange(GetEnvironmentBasePaths(LinkEnvironment));
			LinkAction.ProducedItems.Add(OutputFile);
			LinkAction.bCanExecuteRemotely = false;
			LinkAction.bCanExecuteInUBA = false;
			LinkAction.StatusDescription = OutputFile.Location.GetFileName();
			LinkAction.CommandVersion = Info.ClangVersionString;

			foreach (FileItem InputFile in LinkEnvironment.InputFiles)
			{
				LinkAction.PrerequisiteItems.Add(InputFile);
			}

			DirectoryReference IntermediateBase = LinkEnvironment.IntermediateDirectory
				?? DirectoryReference.Combine((ProjectFile?.Directory ?? Unreal.EngineDirectory), "Intermediate", "Build", LinkEnvironment.Platform.ToString());

			if (LinkEnvironment.bIsBuildingLibrary)
			{
				FileReference ListPath = FileReference.Combine(IntermediateBase, $"ArchiveList_{LinkEnvironment.OutputFilePath.GetFileNameWithoutExtension()}.tmp");
				List<string> Lines = LinkEnvironment.InputFiles.Select(f => f.AbsolutePath).ToList();
				FileItem ListItem = Graph.CreateIntermediateTextFile(ListPath, Lines);
				LinkAction.PrerequisiteItems.Add(ListItem);

				LinkAction.CommandPath = Info.Archiver;
				LinkAction.CommandDescription = "Archive";
				LinkAction.CommandArguments = $"-static -o \"{OutputFile.AbsolutePath}\" -filelist \"{ListPath.FullName}\"";
				return OutputFile;
			}

			List<string> LinkArgs = new();
			bool bIsSimulator = LinkEnvironment.Architecture == UnrealArch.IOSSimulator;
			string PlatformName = bIsSimulator ? "ios-simulator" : "ios";
			LinkArgs.Add($"--target={GetTargetTriple(LinkEnvironment.Architecture)}");
			LinkArgs.Add($"-isysroot \"{NormalizeCommandLinePath(GetSDKDir(LinkEnvironment.Architecture))}\"");
			LinkArgs.Add("-stdlib=libc++");
			LinkArgs.Add("-fuse-ld=lld");
			LinkArgs.Add($"-Wl,-platform_version,{PlatformName},{ProjectSettings.RuntimeVersion},{GetSDKVersionForArch(LinkEnvironment.Architecture)}");
			LinkArgs.Add("-Wl,-dead_strip");
			LinkArgs.Add("-ObjC");
			LinkArgs.Add("-Wl,-rpath,@executable_path/Frameworks");

			if (LinkEnvironment.bIsBuildingDLL)
			{
				LinkArgs.Add("-dynamiclib");
				LinkArgs.Add("-Wl,-export_dynamic");
				string InstallName = LinkEnvironment.InstallName
					?? $"@executable_path/Frameworks/{LinkEnvironment.OutputFilePath.MakeRelativeTo(LinkEnvironment.OutputFilePath.Directory.ParentDirectory!)}";
				LinkArgs.Add($"-Wl,-install_name,{InstallName}");
				LinkArgs.Add("-Wl,-rpath,@loader_path/Frameworks");
			}

			if (LinkEnvironment.bAllowLTCG)
			{
				LinkArgs.Add("-flto");
			}

			foreach (DirectoryReference LibraryPath in LinkEnvironment.SystemLibraryPaths)
			{
				LinkArgs.Add($"-L\"{NormalizeCommandLinePath(LibraryPath)}\"");
			}

			foreach (string AdditionalLibrary in LinkEnvironment.SystemLibraries)
			{
				LinkArgs.Add($"-l{AdditionalLibrary}");
			}

			foreach (FileReference Library in LinkEnvironment.Libraries)
			{
				FileItem LibFile = FileItem.GetItemByFileReference(Library);
				LinkAction.PrerequisiteItems.Add(LibFile);
				LinkArgs.Add($"\"{NormalizeCommandLinePath(Library)}\"");
			}

			foreach (string Framework in LinkEnvironment.Frameworks)
			{
				LinkArgs.Add("-framework");
				LinkArgs.Add(Framework);
			}

			foreach (UEBuildFramework Framework in LinkEnvironment.AdditionalFrameworks)
			{
				DirectoryReference? FrameworkDirectory = Framework.GetFrameworkDirectory(LinkEnvironment.Platform, LinkEnvironment.Architecture, Logger);
				if (FrameworkDirectory != null)
				{
					string FrameworkDir = FrameworkDirectory.FullName;
					if (FrameworkDir.EndsWith(".framework", StringComparison.OrdinalIgnoreCase))
					{
						FrameworkDir = Path.GetDirectoryName(FrameworkDir)!;
					}
					LinkArgs.Add($"-F\"{NormalizeCommandLinePath(new DirectoryReference(FrameworkDir))}\"");
				}
				LinkArgs.Add("-framework");
				LinkArgs.Add(Framework.Name);
			}

			foreach (string Framework in LinkEnvironment.WeakFrameworks)
			{
				LinkArgs.Add("-weak_framework");
				LinkArgs.Add(Framework);
			}

			if (LinkEnvironment.bCreateMapFile)
			{
				FileItem MapFile = FileItem.GetItemByFileReference(new FileReference(OutputFile.Location.FullName + ".map"));
				LinkArgs.Add($"-Wl,-map,\"{NormalizeCommandLinePath(MapFile)}\"");
				LinkAction.ProducedItems.Add(MapFile);
			}

			foreach (FileItem InputFile in LinkEnvironment.InputFiles)
			{
				LinkArgs.Add($"\"{NormalizeCommandLinePath(InputFile)}\"");
			}

			string ExtraFlags = LinkEnvironment.Configuration == CppConfiguration.Shipping
				? ProjectSettings.AdditionalShippingLinkerFlags
				: ProjectSettings.AdditionalLinkerFlags;
			if (!String.IsNullOrWhiteSpace(ExtraFlags))
			{
				LinkArgs.Add(ExtraFlags);
			}
			if (!String.IsNullOrWhiteSpace(LinkEnvironment.AdditionalArguments))
			{
				LinkArgs.Add(LinkEnvironment.AdditionalArguments);
			}

			LinkArgs.Add($"-o \"{NormalizeCommandLinePath(OutputFile)}\"");

			FileReference ResponsePath = FileReference.Combine(IntermediateBase, $"LinkFileList_{LinkEnvironment.OutputFilePath.GetFileNameWithoutExtension()}.rsp");
			FileItem ResponseItem = Graph.CreateIntermediateTextFile(ResponsePath, LinkArgs);
			LinkAction.PrerequisiteItems.Add(ResponseItem);

			FileReference LinkDriverPath = FileReference.Combine(XCrossRoot, "bin", "xcross-ld.exe");
			LinkAction.CommandPath = FileReference.Exists(LinkDriverPath) ? LinkDriverPath : Info.Clang;
			LinkAction.CommandDescription = "Link";
			LinkAction.CommandArguments = $"@\"{NormalizeCommandLinePath(ResponseItem)}\"";

			return OutputFile;
		}

		public override ICollection<FileItem> PostBuild(ReadOnlyTargetRules Target, FileItem Executable, LinkEnvironment BinaryLinkEnvironment, IActionGraphBuilder Graph)
		{
			List<FileItem> OutputFiles = new List<FileItem>(base.PostBuild(Target, Executable, BinaryLinkEnvironment, Graph));

			if (BinaryLinkEnvironment.bIsBuildingLibrary)
			{
				return OutputFiles;
			}

			// Package the linked executable directly. Windows llvm-strip can move
			// __TEXT past the Mach-O header on large arm64 images (iOS EBADMACHO).
			if (BinaryLinkEnvironment.bIsBuildingDLL && (Target.IOSPlatform.bStripSymbols || Target.Configuration == UnrealTargetConfiguration.Shipping))
			{
				FileReference StripExe = FileReference.Combine(XCrossRoot, "bin", "xcross-strip.exe");
				if (FileReference.Exists(StripExe))
				{
					FileItem StrippedOut = FileItem.GetItemByFileReference(new FileReference(Executable.AbsolutePath + ".stripped"));
					Action StripAction = Graph.CreateAction(ActionType.CreateAppBundle);
					StripAction.WorkingDirectory = Unreal.EngineSourceDirectory;
					StripAction.CommandPath = StripExe;
					StripAction.CommandArguments = $"-x \"{Executable.AbsolutePath}\" -o \"{StrippedOut.AbsolutePath}\"";
					StripAction.PrerequisiteItems.Add(Executable);
					StripAction.ProducedItems.Add(StrippedOut);
					StripAction.bCanExecuteRemotely = false;
					StripAction.bCanExecuteInUBA = false;
					StripAction.StatusDescription = $"Strip {Executable.Location.GetFileName()}";
					OutputFiles.Add(StrippedOut);
				}
			}

			// Packaging (.app/.ipa + rcodesign) is handled natively on Windows by xcross-pack via UAT IOSPlatform.Automation.cs.
			return OutputFiles;
		}
	}
}
