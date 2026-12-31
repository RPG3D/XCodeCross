# Godot 4.9 .NET · iPhone 真机原生链接

本脚本复现 Windows 上的两段构建：将带 C# 支持的 Godot 真机模板库链接成主程序，以及用 .NET 10 NativeAOT 把游戏程序集编译成动态库。它不构建 Godot 引擎、不替代资源导出，也不生成 IPA。共用设置见[Windows iOS 适配入口](../../docs/windows-ios-adapters.md)。

## 输入

- 匹配的 Godot 4.9.dev.mono 模板、Godot.NET.Sdk 和 GodotSharp。测试使用相同源码版本 `7bd9851873` 的 `libgodot.ios.template_release.arm64.a`。不要使用名字含 simulator 的归档。
- 本机 .NET SDK 10、Windows x64 的 ILCompiler 和 iOS ARM64 的 NativeAOT 运行包，两者均为 10.0.15。脚本读取 `NUGET_PACKAGES`、默认用户缓存或 `--nuget`，不会自动安装。运行包需要 `runtimes/ios-arm64/native` 和 `lib/net10.0` 两个子目录。
- 将 `GODOT_CSPROJ` 指向游戏项目，`GODOT_TEMPLATE` 指向设备静态库，`GODOT_DLL` 指向本轮 ExportRelease 输出的游戏 DLL。该目录需要包含依赖 DLL，避免使用混有其他平台或 Editor 程序集的输出。

```powershell
dotnet build "$env:GODOT_CSPROJ" -c ExportRelease -p:GodotTargetPlatform=ios `
  -p:PublishAot=false -p:UseNativeAOTRuntime=false -p:PublishAotUsingRuntimePack=false `
  -p:CopyLocalLockFileAssemblies=true
if ($LASTEXITCODE) { throw 'Managed build failed' }
```

本机常规 `dotnet publish -r ios-arm64` 曾报 NETSDK1203，因此先生成含 iOS 平台宏的托管程序集，再显式调用 Windows ILCompiler 的 `--targetos:ios --targetarch:arm64`。另将 `GODOT_RDXML` 指向项目原有的反射保留文件，项目不需要时可省略 `--rdxml`。

## 链接

```powershell
python -B adapters/windows_ios/godot49.py `
  --assembly "$env:GODOT_DLL" --template "$env:GODOT_TEMPLATE" `
  --rdxml "$env:GODOT_RDXML" --swift-lib "$env:IPHONEOS_SWIFT_LIB" `
  --profile xcode-26.5 --output out/godot49-device
```

输出目录需不存在。`--swift-lib` 接受同版 Xcode 真机 Swift 库目录。默认的 `godot49-plugins.cpp` 只适合没有原生插件的工程。存在原生插件时用 `--plugins` 提供实际导出的初始化 C++ 并核对插件库依赖。

**本次验证采用了链接占位。** 缓存中缺少 `libswiftCompatibility56.a`，离线复测时用 `--probe-anchor` 替换上面整组 `--swift-lib <目录>`。该开关只提供 Swift FORCE_LOAD 符号，不实现运行时功能。不得将此结果视为可部署的游戏。正常模式不会自动加入该标记，真实 Swift 库路径仍需验证。

- `GodotGame` 是设备主程序，目标为 iOS 15.0。动态库是 `<程序集名>.dylib`，安装名为 `@rpath/<程序集名>.dylib`，必须导出 `_godotsharp_game_main_init`。
- `godot49-ilc.txt` 保留了本次裁剪、特性开关和 CoreLib 非托管入口设置。库加载失败时检查项目的程序集名、导出符号与真实 bundle 路径。反射或 JSON 失败时检查 rd.xml 和裁剪警告。
- 下一阶段还需同一项目的 iOS PCK、真实插件初始化、动态库嵌入与签名以及设备首帧验证。该适配只覆盖编译，VS Code 目前仍以 Unreal 为目标。
